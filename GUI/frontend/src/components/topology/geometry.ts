import type { BeamGeometry, Coil } from "./types";

/**
 * 剖面图坐标：两个视图共用一个 viewBox，单位接近 1280 宽页面上的像素。线圈坐标相对各自视图中心，y 向下为正。
 * 尺寸取自 params/coils.yaml 的几何说明，径向间隙放大到看得清，不按比例。
 */
export const WIDTH = 1000;
export const SIDE_X = 330;
export const END_X = 795;
/** 线圈最外缘到视图中心的距离，以及标签卡到最外缘的间隙（放串联电阻）。 */
export const REACH = 143;
export const LEAD_GAP = 50;
const MARGIN = 6;
/** 侧视里 Z 向每毫米的像素数。 */
const AXIAL = 1.42;
export const BARREL = { half: 150 * AXIAL, inner: 98, outer: 107 };
/** 桶壁在 z = 0 处的两个贯穿孔的半径：沿 X 的 Φ30 过 Probe 光，沿 Y 的 Φ25。 */
export const HOLE = { x: 23, y: 12.5 * AXIAL };
export const CELL = 11;
const MAIN_INNER = 119;
const MAIN_WIDTH = 26;
const SOLENOID_R = 92;
const COSINE_R = 113;
const HH_R = 64;
const HH_OFFSET = 32;
/** 14 匝小线圈各组的位置（mm）与根数。 */
const SOLENOID_GROUPS = [[-75, 1], [-45, 4], [-15, 2], [15, 2], [45, 4], [75, 1]] as const;
const SOLENOID_PITCH = 8;
/** Cosine 每象限三根导线离 X 轴的角度（度），四个象限镜像，各 12 根；产生 X 向场的一组密集在 ±Y 侧。 */
const COSINE_ANGLES = { x: [33.56, 60.02, 78.2], y: [10.61, 30, 56.45] };

export type View = "side" | "end";
/** wire 是导线或绕组截面，body 是线圈骨架的侧影。 */
export type Mark = { part: "wire" | "body" } & (
  | { kind: "rect"; x: number; y: number; w: number; h: number }
  | { kind: "dot"; x: number; y: number; r: number }
  | { kind: "ring"; r: number; width: number }
);

const DRAWABLE = new Set(["stack-z", "solenoid-z", "helmholtz-x", "helmholtz-y", "helmholtz-z", "cosine-x", "cosine-y"]);

/** 线圈在图上的位置；画法未登记或认不出时为 undefined。 */
export function coilSlot(coil: Coil): string | undefined {
  const slot = `${coil.shape}-${coil.axis}`;
  return DRAWABLE.has(slot) ? slot : undefined;
}

/** 主线圈各组的中心与高度；高度随匝数变化，匝数未登记时等高。 */
export function stackGroups(coil: Coil): { x: number; h: number }[] {
  const turns = Array.isArray(coil.turns) && coil.turns.length ? coil.turns : new Array<number>(8).fill(1);
  const most = Math.max(...turns);
  return turns.map((count, index) => ({
    x: (index - (turns.length - 1) / 2) * 30 * AXIAL, h: 10 + 14 * (count / most),
  }));
}

/** 一对环的侧影：两条长边，绕组截面在两端。 */
function pair(horizontal: boolean): Mark[] {
  return [-HH_OFFSET, HH_OFFSET].flatMap(at => {
    const rect = (part: Mark["part"], from: number, length: number, size: number): Mark => horizontal
      ? { part, kind: "rect", x: from, y: at - size / 2, w: length, h: size }
      : { part, kind: "rect", x: at - size / 2, y: from, w: size, h: length };
    return [rect("body", -HH_R, 2 * HH_R, 6), rect("wire", -HH_R - 5, 10, 10), rect("wire", HH_R - 5, 10, 10)];
  });
}

/** Cosine 12 根导线在端视里的位置；axis 是线圈产生的场的方向。 */
export function cosineWires(axis: "x" | "y"): { x: number; y: number }[] {
  return COSINE_ANGLES[axis].flatMap(degree => {
    const x = COSINE_R * Math.cos(degree * Math.PI / 180), y = COSINE_R * Math.sin(degree * Math.PI / 180);
    return [[1, 1], [1, -1], [-1, 1], [-1, -1]].map(([a, b]) => ({ x: a * x, y: b * y }));
  });
}

/** 一个线圈在某个视图里的全部图形；该视图看不到它时为空。 */
export function coilMarks(coil: Coil, view: View): Mark[] {
  const side = view === "side";
  switch (coilSlot(coil)) {
    case "stack-z":
      return side ? stackGroups(coil).flatMap(({ x, h }): Mark[] => [
        { part: "wire", kind: "rect", x: x - MAIN_WIDTH / 2, y: -MAIN_INNER - h, w: MAIN_WIDTH, h },
        { part: "wire", kind: "rect", x: x - MAIN_WIDTH / 2, y: MAIN_INNER, w: MAIN_WIDTH, h },
      ]) : [{ part: "body", kind: "ring", r: 131, width: 16 }];
    case "solenoid-z":
      return side ? SOLENOID_GROUPS.flatMap(([z, count]) => Array.from({ length: count }, (_, index): Mark[] => {
        const x = z * AXIAL + (index - (count - 1) / 2) * SOLENOID_PITCH;
        return [{ part: "wire", kind: "dot", x, y: -SOLENOID_R, r: 3.4 }, { part: "wire", kind: "dot", x, y: SOLENOID_R, r: 3.4 }];
      }).flat()) : [{ part: "wire", kind: "ring", r: SOLENOID_R, width: 4 }];
    case "helmholtz-x":
      return side ? [{ part: "body", kind: "ring", r: HH_R, width: 8 }] : pair(false);
    case "helmholtz-y":
      return pair(true);
    case "helmholtz-z":
      return side ? pair(false) : [{ part: "body", kind: "ring", r: HH_R, width: 8 }];
    case "cosine-x":
      return side ? [-COSINE_R, COSINE_R].map((y): Mark => ({ part: "wire", kind: "rect", x: -BARREL.half + 4, y: y - 2, w: 2 * BARREL.half - 8, h: 4 }))
        : cosineWires("x").map(({ x, y }): Mark => ({ part: "wire", kind: "dot", x, y, r: 3.1 }));
    case "cosine-y":
      return side ? [] : cosineWires("y").map(({ x, y }): Mark => ({ part: "wire", kind: "rect", x: x - 2.9, y: y - 2.9, w: 5.8, h: 5.8 }));
    default:
      return [];
  }
}

/** 端视里的桶壁：被上下、左右两对通孔断成四段。 */
export function barrelArcs(): string[] {
  const { inner, outer } = BARREL;
  return [[1, 1], [-1, 1], [-1, -1], [1, -1]].map(([a, b]) => {
    const at = (r: number, side: "x" | "y") => side === "x"
      ? `${(a * Math.sqrt(r * r - HOLE.x ** 2)).toFixed(1)} ${b * HOLE.x}` : `${a * HOLE.y} ${(b * Math.sqrt(r * r - HOLE.y ** 2)).toFixed(1)}`;
    const sweep = a * b > 0 ? 1 : 0;
    return `M${at(outer, "x")}A${outer} ${outer} 0 0 ${sweep} ${at(outer, "y")}L${at(inner, "y")}A${inner} ${inner} 0 0 ${1 - sweep} ${at(inner, "x")}Z`;
  });
}

export type CardId = "pump" | "main" | "x" | "y" | "z" | "heat" | "readout" | "probe";
type Slot = { row: "top" | "bottom"; x: number; w: number; columns: number };

/** 标签卡的固定横向位置；每张卡都压在自己引线的正上方或正下方，引线不需要互相穿过。 */
export const CARD_SLOTS: Record<CardId, Slot> = {
  pump: { row: "top", x: 6, w: 324, columns: 2 },
  main: { row: "top", x: 342, w: 218, columns: 1 },
  x: { row: "top", x: 572, w: 212, columns: 1 },
  y: { row: "top", x: 796, w: 198, columns: 1 },
  z: { row: "bottom", x: 56, w: 206, columns: 1 },
  heat: { row: "bottom", x: 274, w: 174, columns: 1 },
  readout: { row: "bottom", x: 458, w: 176, columns: 1 },
  probe: { row: "bottom", x: 644, w: 350, columns: 2 },
};

/** Bell-Bloom 的 Pump 从右侧和 Probe 一起进来，它的卡片跟到右下，与 Probe 各占一半。 */
const BELL_BLOOM_SLOTS: Record<CardId, Slot> = {
  ...CARD_SLOTS,
  pump: { row: "bottom", x: 644, w: 170, columns: 1 },
  probe: { row: "bottom", x: 824, w: 170, columns: 1 },
};
export const cardSlots = (beam?: BeamGeometry | null) => beam === "bell-bloom" ? BELL_BLOOM_SLOTS : CARD_SLOTS;

/** 卡片内各行的高度，与 setupTopology.css 中 .sd-card 的固定行高一致。 */
const CARD = { padding: 9, header: 20, row: 38, record: 18, timing: 15, alert: 15, alertPadding: 9 };
/** timing 与 alert 是行数。 */
export type RowExtent = { record: boolean; timing: number; alert: number };

/** 11 px 文字在标签卡一列里占几行；中文按 11 px、其余按 6.4 px 估宽，每行留一个字的断行余量。 */
export function textLines({ w, columns }: Pick<Slot, "w" | "columns">, text: string): number {
  const length = [...text].reduce((sum, char) => sum + (char.charCodeAt(0) > 0x2e80 ? 11 : 6.4), 0);
  return Math.max(1, Math.ceil(length / (w / columns - 18 - 11)));
}

export function rowHeight(row: RowExtent): number {
  return CARD.row + (row.record ? CARD.record : 0) + row.timing * CARD.timing + (row.alert ? row.alert * CARD.alert + CARD.alertPadding : 0);
}

/** 按列排好后每一排的高度。 */
export function cardRows(rows: RowExtent[], columns: number): number[] {
  const heights: number[] = [];
  rows.forEach((row, index) => {
    const line = Math.floor(index / columns);
    heights[line] = Math.max(heights[line] ?? 0, rowHeight(row));
  });
  return heights;
}

export type Box = { x: number; y: number; w: number; h: number };
export type Layout = { height: number; cy: number; cards: Record<CardId, Box>; slots: Record<CardId, Slot> };

/** 由各卡片的行数算出图高、视图中心和卡片位置；上排贴顶，下排贴着最外层线圈留出引线间隙。 */
export function layoutDiagram(rows: Record<CardId, RowExtent[]>, beam?: BeamGeometry | null): Layout {
  const slots = cardSlots(beam);
  const ids = Object.keys(slots) as CardId[];
  const size = (id: CardId) => CARD.padding + CARD.header
    + (rows[id].length ? cardRows(rows[id], slots[id].columns).reduce((sum, value) => sum + value, 0) : CARD.row);
  const tallest = (row: Slot["row"]) => Math.max(...ids.filter(id => slots[id].row === row).map(size));
  const cy = MARGIN + tallest("top") + LEAD_GAP + REACH;
  const bottom = cy + REACH + LEAD_GAP;
  const cards = Object.fromEntries(ids.map(id => {
    const slot = slots[id];
    return [id, { x: slot.x, y: slot.row === "top" ? MARGIN : bottom, w: slot.w, h: size(id) }];
  })) as Record<CardId, Box>;
  return { height: bottom + tallest("bottom") + MARGIN, cy, cards, slots };
}

type Point = [number, number];
/** resistor 是串联电阻符号的中心；分叉出去的引线没有自己的电阻。 */
export type Leader = { points: Point[]; resistor?: Point; label: "left" | "right" };

/** 从标签卡到线圈的直角引线；线圈不在这张卡能接到的位置时为 undefined。 */
export function leaderTo(card: CardId, coil: Coil, layout: Layout): Leader | undefined {
  const { cy, cards } = layout;
  const box = cards[card];
  const top = CARD_SLOTS[card].row === "top";
  const start = top ? box.y + box.h : box.y;
  const resistorY = cy + (top ? -1 : 1) * (REACH + LEAD_GAP / 2);
  const route = (x: number, label: Leader["label"], ...rest: Point[]): Leader =>
    ({ points: [[x, start], ...rest.map(([px, py]): Point => [px, cy + py])], resistor: [x, resistorY], label });
  // 主线圈各组之间的空隙，进桶内的引线从这里穿过。
  const gap = (z: number) => SIDE_X + z * AXIAL;
  const stackEnd = (near: number) => stackGroups(coil)
    .reduce((best, group) => Math.abs(group.x - near) < Math.abs(best.x - near) ? group : best);
  switch (`${card}:${coilSlot(coil)}`) {
    case "main:stack-z": {
      const group = stackEnd(45 * AXIAL);
      return route(SIDE_X + group.x, "right", [SIDE_X + group.x, -MAIN_INNER - group.h]);
    }
    case "main:solenoid-z":
      return route(gap(30), "right", [gap(30), -SOLENOID_R], [gap(45) - 1.5 * SOLENOID_PITCH - 4, -SOLENOID_R]);
    case "main:helmholtz-z":
      return route(gap(30), "right", [gap(30), -HH_R + 8], [SIDE_X + HH_OFFSET + 3, -HH_R + 8]);
    case "z:stack-z": {
      const group = stackEnd(-75 * AXIAL);
      return route(SIDE_X + group.x, "left", [SIDE_X + group.x, MAIN_INNER + group.h]);
    }
    case "z:solenoid-z":
      return route(gap(-60), "left", [gap(-60), SOLENOID_R], [gap(-45) - 1.5 * SOLENOID_PITCH - 4, SOLENOID_R]);
    case "z:helmholtz-z":
      return route(gap(-60), "left", [gap(-60), REACH + 4], [gap(-30), REACH + 4], [gap(-30), HH_R - 8], [SIDE_X - HH_OFFSET - 3, HH_R - 8]);
    case "x:cosine-x": {
      const wire = cosineWires("x").reduce((best, item) => item.y < best.y || item.y === best.y && item.x < best.x ? item : best);
      return route(END_X + wire.x, "left", [END_X + wire.x, wire.y]);
    }
    case "x:helmholtz-x":
      return route(END_X - HH_OFFSET, "left", [END_X - HH_OFFSET, -HH_R - 5]);
    case "y:cosine-y": {
      const x = COSINE_R * Math.cos(Math.PI / 6);
      return route(END_X + x, "right", [END_X + x, -COSINE_R / 2]);
    }
    case "y:helmholtz-y": {
      const x = END_X + COSINE_R * Math.cos(Math.PI / 6);
      return route(x, "right", [x, -HH_OFFSET], [END_X + HH_R + 5, -HH_OFFSET]);
    }
    default:
      return undefined;
  }
}

/** 一张卡到它各个线圈的引线：第一条带电阻，其余（候选线圈）在电阻之后从同一根线上分出。 */
export function cardLeaders(card: CardId, coils: Coil[], layout: Layout): { coil: Coil; leader: Leader }[] {
  const found = coils.flatMap(coil => { const leader = leaderTo(card, coil, layout); return leader ? [{ coil, leader }] : []; });
  const trunk = found[0]?.leader.points[0][0];
  const branchY = layout.cy + (CARD_SLOTS[card].row === "top" ? -1 : 1) * (REACH + 6);
  return found.map(({ coil, leader }, index) => {
    if (!index) return { coil, leader };
    const [[x], ...rest] = leader.points;
    return { coil, leader: { ...leader, resistor: undefined, points: [[trunk, branchY], ...(x === trunk ? [] : [[x, branchY] as Point]), ...rest] } };
  });
}

/** 光路与读出引线上的固定横坐标。 */
export const PROBE_X = 980;
export const DETECTOR_X = 612;
