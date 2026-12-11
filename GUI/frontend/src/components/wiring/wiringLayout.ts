import {
  compareNames, endpointKey, linkKey, linkText, type Link, type LinkKind, type WiringEndpoint,
} from "./wiringTypes";

/**
 * v3 接线清单没有坐标：画布按信号流自上而下分三段，器件在段内排成行，连线画成曲线。
 *
 * 读图约定（界面不显示说明，改布局前先读这里）：
 * - 分段：只做源（只有输出）的器件在最上段，既接又出的仪器在中间段，只做负载（只有输入）的在最下段；
 *   两端都判不出方向的器件也放最下段。端口方向 out → in 定源与负载；未建档器件没有方向，靠对端端口定位。
 *   三段是粗分层，四级以上链路会折叠到同一段。
 * - 段内顺序：按上游器件的位置取平均以减少交叉；最上段按扇出数排序，时钟、触发这类源自然置顶；
 *   仍同分时按器件名拼音排序，排序规则固定，不随运行环境的默认语言变化。
 * - 每行最多 MAX_PER_ROW 个器件，超出的同段器件折到下一行。
 * - 端口画成小方块、不写文字：器件上边是接入的端口（输入），下边是接出的端口（输出），
 *   同一行连线的端口在左右边。端口全名放进悬停提示与无障碍名称，改布局时不要把文字加回方块上。
 * - 束线：同一端口连出多根线时画成一条主干再分支，表示同一个端口的多根线，不代表现场有分配器；
 *   主干不可点选，每条分支仍是一条可点选的连线。
 * - 连线标签只在选中该连线时绘制，避免多条线共用中点时叠字；完整标签在连线列表与链路文本里。
 * - 悬停器件时只高亮与它相连的连线，其余淡化。
 */
export const PIN_SIZE = 16;
export const NAME_HEIGHT = 26;
export const MAX_PER_ROW = 3;
const MIN_BOX_WIDTH = 140;
const PIN_GAP = 8;
const SIDE_STEP = 18;
const BOX_PADDING = 8;
const COLUMN_GAP = 56;
const BAND_GAP = 72;
const SUBROW_GAP = 40;
const MARGIN = 32;
const TRUNK_MIN = 32;
const TRUNK_MAX = 96;
const LABEL_CHAR = 7;
const LABEL_WIDE_CHAR = 12;

export type PortDirection = "in" | "out" | null;
export type DirectionOf = (device: string, port: string) => PortDirection;
export type PinSide = "top" | "bottom" | "left" | "right";

/** 端口方块；x、y 是连线端点，落在器件边框上。 */
export type LayoutPin = { device: string; port: string; side: PinSide; x: number; y: number; channel: string };

export type LayoutBox = {
  name: string;
  x: number;
  y: number;
  width: number;
  height: number;
  band: number;
  row: number;
  nameY: number;
  pins: LayoutPin[];
};

export type LayoutLink = {
  index: number;
  key: string;
  kind: LinkKind;
  text: string;
  label: string;
  tone: string;
  path: string;
  labelX: number;
  labelY: number;
  a: WiringEndpoint;
  b: WiringEndpoint;
  devices: [string, string];
};

/** 同一端口连出多根线时的主干；分支仍各自是一条可点选的连线。 */
export type LayoutTrunk = {
  key: string;
  path: string;
  tone: string;
  linkIndexes: number[];
  devices: string[];
};

export type Layout = { width: number; height: number; boxes: LayoutBox[]; links: LayoutLink[]; trunks: LayoutTrunk[] };

export type LayoutDevice = { name: string; ports: string[] };

type Side = "left" | "right";
type Point = { x: number; y: number };
type Shape = { path: string; labelX: number; labelY: number };

/** 规范端口写法「分组 / 端口名」拆成两部分；没有分组时分组为空串。 */
export function splitPortLabel(label: string): { group: string; name: string } {
  const index = label.indexOf(" / ");
  return index < 0 ? { group: "", name: label } : { group: label.slice(0, index), name: label.slice(index + 3) };
}

const CHANNELS: [RegExp, string][] = [
  [/^ch\s*1$/i, "ch1"],
  [/^ch\s*2$/i, "ch2"],
  [/^ch\s*3$/i, "ch3"],
  [/^ch\s*4$/i, "ch4"],
  [/时钟|clock/i, "clock"],
  [/辅助|aux/i, "aux"],
  [/signal input|输入/i, "input"],
  [/signal output|输出/i, "output"],
];

/** 端口方块的配色按分组归类，同一通道在所有器件上同色；认不出的分组用中性色。 */
export function channelOf(group: string): string {
  const value = group.trim();
  for (const [pattern, name] of CHANNELS) if (pattern.test(value)) return name;
  return "other";
}

/** 连线按标签归类成几种信号，决定线条的粗细与线型。 */
export function toneOf(label: string): string {
  const value = label.trim();
  if (/MHz|时钟|clock/i.test(value)) return "clock";
  if (/触发|同步|trig/i.test(value)) return "trigger";
  if (/探测|PDB|差分|采样/i.test(value)) return "sense";
  if (/磁场|驱动|电流|载波|功放|线圈/i.test(value)) return "drive";
  if (/光功率|功率/i.test(value)) return "power";
  return "other";
}

/** 估算标签像素宽度：中日韩字符按宽字符计，其余按半角计。 */
export function labelWidth(text: string): number {
  let width = 0;
  for (const character of text) width += /[\u2e80-\u9fff\uff00-\uffef]/.test(character) ? LABEL_WIDE_CHAR : LABEL_CHAR;
  return width + 12;
}

/** 补齐连线引用到的器件与端口，保证每根线都能画出来。 */
function completeDevices(devices: LayoutDevice[], links: Link[]): LayoutDevice[] {
  const order = devices.map(device => ({ name: device.name, ports: [...device.ports] }));
  const index = new Map(order.map((device, position) => [device.name, position]));
  for (const link of links) {
    for (const endpoint of [link.a, link.b]) {
      let position = index.get(endpoint.device);
      if (position === undefined) {
        position = order.length;
        index.set(endpoint.device, position);
        order.push({ name: endpoint.device, ports: [] });
      }
      if (!order[position].ports.includes(endpoint.port)) order[position].ports.push(endpoint.port);
    }
  }
  return order;
}

/** 连线两端按端口方向定出源与负载；两端冲突或都无方向时返回 null。 */
function directedEnds(link: Link, directionOf: DirectionOf): [WiringEndpoint, WiringEndpoint] | null {
  if (link.kind === "internal") return null;
  const fromA = directionOf(link.a.device, link.a.port);
  const fromB = directionOf(link.b.device, link.b.port);
  // 输出端即源；未建档器件没有方向，靠对端的输出或输入定位。
  if (fromA === "out" && fromB !== "out") return [link.a, link.b];
  if (fromB === "out" && fromA !== "out") return [link.b, link.a];
  if (fromA === "in" && fromB === null) return [link.b, link.a];
  if (fromB === "in" && fromA === null) return [link.a, link.b];
  return null;
}

function directedGraph(links: Link[], directionOf: DirectionOf) {
  const edges = new Map<string, Set<string>>();
  const touched = new Set<string>();
  for (const link of links) {
    const ends = directedEnds(link, directionOf);
    if (!ends) continue;
    const [source, target] = ends;
    if (source.device === target.device) continue;
    touched.add(source.device);
    touched.add(target.device);
    const targets = edges.get(source.device) ?? new Set<string>();
    targets.add(target.device);
    edges.set(source.device, targets);
  }
  return { edges, touched };
}

/** 三段分层：纯源在第 0 段，既接又出的在第 1 段，纯负载与无方向的器件在第 2 段。 */
function assignBands(devices: LayoutDevice[], links: Link[], directionOf: DirectionOf): Map<string, number> {
  const { edges, touched } = directedGraph(links, directionOf);
  const incoming = new Map<string, number>();
  for (const targets of edges.values()) {
    for (const target of targets) incoming.set(target, (incoming.get(target) ?? 0) + 1);
  }
  const band = new Map<string, number>();
  for (const device of devices) {
    const hasOut = (edges.get(device.name)?.size ?? 0) > 0;
    const hasIn = (incoming.get(device.name) ?? 0) > 0;
    band.set(device.name, !touched.has(device.name) || (hasIn && !hasOut) ? 2 : hasOut && !hasIn ? 0 : 1);
  }
  return band;
}

function orderBands(devices: LayoutDevice[], links: Link[], bands: Map<string, number>, directionOf: DirectionOf): string[][] {
  const { edges } = directedGraph(links, directionOf);
  const byBand = new Map<number, string[]>();
  for (const device of devices) {
    const band = bands.get(device.name) ?? 2;
    const group = byBand.get(band) ?? [];
    group.push(device.name);
    byBand.set(band, group);
  }
  const position = new Map<string, number>();
  const upstream = (name: string) => {
    const sources: string[] = [];
    for (const [source, targets] of edges) if (targets.has(name)) sources.push(source);
    return sources;
  };
  const barycenter = (name: string) => {
    const placed = upstream(name).filter(source => position.has(source));
    if (!placed.length) return Number.MAX_SAFE_INTEGER;
    return placed.reduce((sum, source) => sum + (position.get(source) ?? 0), 0) / placed.length;
  };
  const maxBand = Math.max(0, ...byBand.keys());
  const ordered: string[][] = [];
  for (let band = 0; band <= maxBand; band++) {
    const group = byBand.get(band) ?? [];
    const sorted = [...group].sort((left, right) => {
      if (band === 0) {
        const fanout = (edges.get(right)?.size ?? 0) - (edges.get(left)?.size ?? 0);
        if (fanout !== 0) return fanout;
      } else {
        const delta = barycenter(left) - barycenter(right);
        if (delta !== 0) return delta;
      }
      return compareNames(left, right);
    });
    sorted.forEach((name, index) => position.set(name, index));
    ordered.push(sorted);
  }
  return ordered;
}

function buildRows(order: string[][]): { band: number; names: string[] }[] {
  const rows: { band: number; names: string[] }[] = [];
  order.forEach((names, band) => {
    for (let start = 0; start < names.length; start += MAX_PER_ROW) {
      rows.push({ band, names: names.slice(start, start + MAX_PER_ROW) });
    }
  });
  return rows;
}

/** 跨行连线的端口方向：上边接入、下边接出。同一行连线的方向要等器件排好位置后再定。 */
function verticalSides(links: Link[], rowOf: Map<string, number>): Map<string, Set<PinSide>> {
  const sides = new Map<string, Set<PinSide>>();
  const add = (endpoint: WiringEndpoint, side: PinSide) => {
    const key = endpointKey(endpoint);
    const set = sides.get(key) ?? new Set<PinSide>();
    set.add(side);
    sides.set(key, set);
  };
  for (const link of links) {
    const fromRow = rowOf.get(link.a.device) ?? 0;
    const toRow = rowOf.get(link.b.device) ?? 0;
    if (fromRow === toRow) continue;
    const [upper, lower] = fromRow < toRow ? [link.a, link.b] : [link.b, link.a];
    add(upper, "bottom");
    add(lower, "top");
  }
  return sides;
}

function shape(from: Point, c1: Point, c2: Point, to: Point): Shape {
  return {
    path: `M ${from.x} ${from.y} C ${c1.x} ${c1.y}, ${c2.x} ${c2.y}, ${to.x} ${to.y}`,
    labelX: 0.125 * from.x + 0.375 * c1.x + 0.375 * c2.x + 0.125 * to.x,
    labelY: (from.y + to.y) / 2,
  };
}

/** 上下走向的连线：先竖直再横向，端口在上下边时最自然。 */
function verticalCurve(from: Point, to: Point): Shape {
  const reach = Math.max(40, Math.abs(to.y - from.y) / 2);
  const down = to.y >= from.y ? 1 : -1;
  return shape(from, { x: from.x, y: from.y + down * reach }, { x: to.x, y: to.y - down * reach }, to);
}

function horizontalCurve(from: Point, fromSide: Side, to: Point, toSide: Side): Shape {
  const bend = Math.max(48, Math.abs(to.x - from.x) / 2);
  return shape(
    from,
    { x: from.x + (fromSide === "right" ? bend : -bend), y: from.y },
    { x: to.x + (toSide === "right" ? bend : -bend), y: to.y },
    to,
  );
}

/** 扇出端：只有一端连了多根线、另一端只连一根时，才把这根线算进该端口的束。 */
function hubOf(link: Link, counts: Map<string, number>): WiringEndpoint | null {
  if (link.kind === "internal") return null;
  const fromA = counts.get(endpointKey(link.a)) ?? 1;
  const fromB = counts.get(endpointKey(link.b)) ?? 1;
  if (fromA > 1 && fromB <= 1) return link.a;
  if (fromB > 1 && fromA <= 1) return link.b;
  return null;
}

export function layoutPlan(devices: LayoutDevice[], links: Link[], directionOf: DirectionOf = () => null): Layout {
  const complete = completeDevices(devices, links);
  const bands = assignBands(complete, links, directionOf);
  const rows = buildRows(orderBands(complete, links, bands, directionOf));
  const rowOf = new Map<string, number>();
  rows.forEach((row, index) => row.names.forEach(name => rowOf.set(name, index)));
  const portsByName = new Map(complete.map(device => [device.name, device.ports]));
  const sides = verticalSides(links, rowOf);
  const sidesOf = (device: string, port: string) => sides.get(endpointKey({ device, port }));

  const split = (name: string) => {
    const ports = portsByName.get(name) ?? [];
    const top = ports.filter(port => sidesOf(name, port)?.has("top"));
    const bottom = ports.filter(port => sidesOf(name, port)?.has("bottom"));
    const side = ports.filter(port => !sidesOf(name, port)?.has("top") && !sidesOf(name, port)?.has("bottom"));
    const rowSpan = (count: number) => Math.max(0, count * (PIN_SIZE + PIN_GAP) - PIN_GAP);
    return {
      top, bottom, side,
      width: Math.max(MIN_BOX_WIDTH, labelWidth(name) + 24, rowSpan(top.length) + 24, rowSpan(bottom.length) + 24),
      height: (top.length ? PIN_SIZE + 6 : 0) + NAME_HEIGHT + (bottom.length ? PIN_SIZE + 6 : 0) + side.length * SIDE_STEP + BOX_PADDING,
    };
  };

  const boxes: LayoutBox[] = [];
  let y = MARGIN;
  let bottom = MARGIN;
  let right = MARGIN;
  rows.forEach((row, rowIndex) => {
    const metrics = row.names.map(split);
    const rowBottom = y + Math.max(NAME_HEIGHT + BOX_PADDING, ...metrics.map(item => item.height));
    let x = MARGIN;
    row.names.forEach((name, column) => {
      const item = metrics[column];
      const topY = y + (item.top.length ? PIN_SIZE + 6 : 0);
      const nameY = topY + NAME_HEIGHT / 2;
      const bottomPinY = y + item.height;
      const sideStart = nameY + NAME_HEIGHT / 2 + SIDE_STEP / 2;
      const pins: LayoutPin[] = [];
      const placeRow = (ports: string[], pinY: number, side: "top" | "bottom") => {
        const span = Math.max(0, ports.length * (PIN_SIZE + PIN_GAP) - PIN_GAP);
        let cursor = x + (item.width - span) / 2;
        for (const port of ports) {
          pins.push({
            device: name, port, side, x: Math.round(cursor + PIN_SIZE / 2), y: pinY,
            channel: channelOf(splitPortLabel(port).group),
          });
          cursor += PIN_SIZE + PIN_GAP;
        }
      };
      placeRow(item.top, y, "top");
      placeRow(item.bottom, bottomPinY, "bottom");
      item.side.forEach((port, index) => {
        pins.push({
          device: name, port, side: "left", x, y: sideStart + index * SIDE_STEP,
          channel: channelOf(splitPortLabel(port).group),
        });
      });
      boxes.push({ name, x, y, width: item.width, height: item.height, band: row.band, row: rowIndex, nameY, pins });
      right = Math.max(right, x + item.width);
      x += item.width + COLUMN_GAP;
    });
    bottom = rowBottom;
    const next = rows[rowIndex + 1];
    y = rowBottom + (next && next.band === row.band ? SUBROW_GAP : BAND_GAP);
  });
  const boxByName = new Map(boxes.map(box => [box.name, box]));

  const anchorOf = (endpoint: WiringEndpoint, side: PinSide): Point => {
    const pin = boxByName.get(endpoint.device)?.pins.find(item => item.port === endpoint.port && item.side === side);
    if (pin) return { x: pin.x, y: pin.y };
    const box = boxByName.get(endpoint.device)!;
    return { x: side === "right" ? box.x + box.width : box.x, y: box.nameY };
  };
  const sideFor = (link: Link): [PinSide, PinSide] => {
    const fromRow = rowOf.get(link.a.device) ?? 0;
    const toRow = rowOf.get(link.b.device) ?? 0;
    if (fromRow !== toRow) return fromRow < toRow ? ["bottom", "top"] : ["top", "bottom"];
    const fromBox = boxByName.get(link.a.device)!;
    const toBox = boxByName.get(link.b.device)!;
    if (toBox.x > fromBox.x) return ["right", "left"];
    if (toBox.x < fromBox.x) return ["left", "right"];
    return fromBox.y <= toBox.y ? ["right", "right"] : ["left", "left"];
  };

  // 同一行连线的端口按相对位置定左右边；一个端口只画一个方块，避免同名重复。
  for (const link of links) {
    const fromRow = rowOf.get(link.a.device) ?? 0;
    const toRow = rowOf.get(link.b.device) ?? 0;
    if (fromRow !== toRow) continue;
    const [fromSide, toSide] = sideFor(link);
    for (const [endpoint, side] of [[link.a, fromSide], [link.b, toSide]] as const) {
      const box = boxByName.get(endpoint.device)!;
      const pin = box.pins.find(item => item.port === endpoint.port && item.side === "left");
      if (pin) {
        pin.side = side;
        pin.x = side === "right" ? box.x + box.width : box.x;
      }
    }
  }

  const curveFor = (link: Link): Shape => {
    const [fromSide, toSide] = sideFor(link);
    const from = anchorOf(link.a, fromSide);
    const to = anchorOf(link.b, toSide);
    return fromSide === "top" || fromSide === "bottom" ? verticalCurve(from, to) : horizontalCurve(from, fromSide as Side, to, toSide as Side);
  };

  const counts = new Map<string, number>();
  for (const link of links) {
    if (link.kind === "internal") continue;
    for (const end of [link.a, link.b]) counts.set(endpointKey(end), (counts.get(endpointKey(end)) ?? 0) + 1);
  }
  const groups = new Map<string, { hub: WiringEndpoint; members: { link: Link; index: number }[] }>();
  links.forEach((link, index) => {
    const hub = hubOf(link, counts);
    if (!hub) return;
    const key = endpointKey(hub);
    const group = groups.get(key) ?? { hub, members: [] };
    group.members.push({ link, index });
    groups.set(key, group);
  });

  const bundled = new Map<number, Shape>();
  const trunks: LayoutTrunk[] = [];
  for (const [key, group] of groups) {
    if (group.members.length < 2) continue;
    const ends = group.members.map(({ link }) => (endpointKey(link.a) === key ? link.b : link.a));
    const targets = ends.map(end => ({ end, box: boxByName.get(end.device)! }));
    const hubRow = rowOf.get(group.hub.device) ?? 0;
    const below = targets.every(target => (rowOf.get(target.end.device) ?? 0) > hubRow);
    const sameRow = targets.every(target => (rowOf.get(target.end.device) ?? 0) === hubRow);
    if (!below && !sameRow) continue;
    const pairs = group.members.map(({ link }) => sideFor(link));
    const hubSide = pairs[0][0];
    // 主干方向必须一致；同行束线还要求目标都朝同一侧，否则分支会画穿器件。
    if (pairs.some(pair => pair[0] !== hubSide)) continue;
    if (sameRow && pairs.some(pair => pair[1] !== pairs[0][1])) continue;
    const hubPoint = anchorOf(group.hub, hubSide);
    const targetPoints = targets.map((target, position) => ({
      point: anchorOf(target.end, pairs[position][1]),
      side: pairs[position][1],
    }));
    let junction: Point;
    let trunkPath: string;
    if (below) {
      const gap = Math.min(...targetPoints.map(target => Math.abs(target.point.y - hubPoint.y)));
      const length = Math.min(TRUNK_MAX, Math.max(TRUNK_MIN, gap / 2));
      junction = { x: hubPoint.x, y: hubPoint.y + length };
      trunkPath = `M ${hubPoint.x} ${hubPoint.y} L ${junction.x} ${junction.y}`;
    } else {
      const gap = Math.min(...targetPoints.map(target => Math.abs(target.point.x - hubPoint.x)));
      const length = Math.min(TRUNK_MAX, Math.max(TRUNK_MIN, gap / 2));
      junction = { x: hubPoint.x + (hubSide === "right" ? length : -length), y: hubPoint.y };
      trunkPath = `M ${hubPoint.x} ${hubPoint.y} L ${junction.x} ${junction.y}`;
    }
    trunks.push({
      key,
      path: trunkPath,
      tone: toneOf(group.members[0].link.label),
      linkIndexes: group.members.map(member => member.index),
      devices: [group.hub.device, ...targets.map(target => target.end.device)],
    });
    group.members.forEach((member, position) => {
      const target = targetPoints[position];
      bundled.set(member.index, below
        ? verticalCurve(junction, target.point)
        : horizontalCurve(junction, hubSide as Side, target.point, target.side as Side));
    });
  }

  const layoutLinks: LayoutLink[] = links.map((link, index) => {
    const curve = bundled.get(index) ?? curveFor(link);
    return {
      index,
      key: `${linkKey(link)}#${index}`,
      kind: link.kind,
      text: linkText(link),
      label: link.label,
      tone: toneOf(link.label),
      path: curve.path,
      labelX: curve.labelX,
      labelY: curve.labelY,
      a: link.a,
      b: link.b,
      devices: [link.a.device, link.b.device],
    };
  });

  return { width: right + MARGIN, height: bottom + MARGIN, boxes, links: layoutLinks, trunks };
}
