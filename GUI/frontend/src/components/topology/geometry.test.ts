import { describe, expect, it } from "vitest";

import { cardLeaders, cardSlots, coilMarks, cosineWires, layoutDiagram, stackGroups, textLines, type CardId, type Layout, type RowExtent } from "./geometry";
import { coil, COILS } from "./testData";

const plain: RowExtent = { record: false, timing: 0, alert: 0 };
const rows = (count: Partial<Record<CardId, RowExtent[]>> = {}) =>
  ({ pump: [plain, plain, plain], main: [plain], x: [plain, plain], y: [plain, plain], z: [plain], heat: [plain, plain], readout: [plain], probe: [plain, plain], ...count }) as Record<CardId, RowExtent[]>;
const find = (id: string) => COILS.find(item => item.id === id)!;

/** 正常接法与换接亥姆霍兹线圈时，每张卡接到的线圈。 */
const HOOKUPS: [string, [CardId, string[]][]][] = [
  ["当前接法", [["main", ["main"]], ["x", ["cos-x"]], ["y", ["cos-y"]], ["z", ["z14"]]]],
  ["全部改接亥姆霍兹", [["main", ["hh-z"]], ["x", ["hh-x"]], ["y", ["hh-y"]], ["z", ["main"]]]],
  ["两个候选线圈", [["main", ["main"]], ["x", ["cos-x", "hh-x"]], ["y", ["cos-y", "hh-y"]], ["z", ["z14", "hh-z"]]]],
];

type Segment = [number, number, number, number];
const segments = (points: [number, number][]): Segment[] => points.slice(1).map(([x, y], index) => [...points[index], x, y]);
const cross = ([ax, ay, bx, by]: Segment, [cx, cy, dx, dy]: Segment) =>
  Math.max(Math.min(ax, bx), Math.min(cx, dx)) <= Math.min(Math.max(ax, bx), Math.max(cx, dx))
  && Math.max(Math.min(ay, by), Math.min(cy, dy)) <= Math.min(Math.max(ay, by), Math.max(cy, dy));

function allLeaders(hookup: [CardId, string[]][], layout: Layout) {
  return hookup.map(([card, ids]) => ({ card, leaders: cardLeaders(card, ids.map(find), layout) }));
}

describe("标签卡排版", () => {
  it("卡片互不重叠，都在图内，上下两排让出视图", () => {
    const tall: RowExtent = { record: true, timing: 2, alert: 4 };
    for (const layout of [layoutDiagram(rows()), layoutDiagram(rows({ x: [tall, tall], readout: [tall, tall, tall], heat: [] })), layoutDiagram(rows({ pump: [tall, tall, tall] }), "bell-bloom")]) {
      const boxes = Object.entries(layout.cards);
      for (const [id, box] of boxes) {
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.w).toBeLessThanOrEqual(1000);
        expect(box.y + box.h).toBeLessThanOrEqual(layout.height);
        for (const [other, b] of boxes) {
          if (id !== other) expect(box.x + box.w <= b.x || b.x + b.w <= box.x || box.y + box.h <= b.y || b.y + b.h <= box.y, `${id} 与 ${other}`).toBe(true);
        }
        expect(layout.slots[id as CardId].row === "top" ? box.y + box.h < layout.cy - 143 : box.y > layout.cy + 143).toBe(true);
      }
    }
  });

  it("长文字按卡片列宽折成多行", () => {
    expect(textLines(cardSlots().y, "缺 Burst")).toBe(1);
    expect(textLines(cardSlots().y, "改法：把 Y方向磁场 改接到一台 DG 通道并更新映射")).toBeGreaterThan(1);
  });
});

describe("引线", () => {
  it.each(HOOKUPS)("%s：走直角，从自己的卡片出发，不同卡片的引线不相交", (_, hookup) => {
    const layout = layoutDiagram(rows());
    const all = allLeaders(hookup, layout);
    for (const [index, { card, leaders }] of all.entries()) {
      expect(leaders).toHaveLength(hookup[index][1].length);
      const box = layout.cards[card];
      const [x, y] = leaders[0].leader.points[0];
      expect(x > box.x && x < box.x + box.w).toBe(true);
      expect(y).toBe(layout.slots[card].row === "top" ? box.y + box.h : box.y);
      for (const { leader } of leaders) for (const [ax, ay, bx, by] of segments(leader.points)) expect(ax === bx || ay === by).toBe(true);
      for (const other of all.slice(index + 1)) {
        for (const a of leaders.flatMap(item => segments(item.leader.points))) for (const b of other.leaders.flatMap(item => segments(item.leader.points))) {
          expect(cross(a, b), `${card} 与 ${other.card}`).toBe(false);
        }
      }
    }
  });

  it("候选线圈共用一个电阻，在电阻之后分叉", () => {
    const layout = layoutDiagram(rows());
    const [first, second] = cardLeaders("x", [find("cos-x"), find("hh-x")], layout);
    expect(first.leader.resistor).toBeDefined();
    expect(second.leader.resistor).toBeUndefined();
    expect(second.leader.points[0][0]).toBe(first.leader.points[0][0]);
    expect(second.leader.points[0][1]).toBeGreaterThan(first.leader.resistor![1]);
  });

  it("线圈不在这张卡能接到的位置时不画引线", () => {
    expect(cardLeaders("x", [find("cos-y")], layoutDiagram(rows()))).toEqual([]);
  });
});

describe("线圈图形", () => {
  it("Cosine 每组 12 根导线、四象限镜像，X 组密集在 ±Y 侧", () => {
    for (const axis of ["x", "y"] as const) {
      const wires = cosineWires(axis);
      expect(wires).toHaveLength(12);
      for (const quadrant of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) expect(wires.filter(wire => wire.x * quadrant[0] > 0 && wire.y * quadrant[1] > 0)).toHaveLength(3);
    }
    const spread = (axis: "x" | "y", side: "x" | "y") => cosineWires(axis).reduce((sum, wire) => sum + Math.abs(wire[side]), 0);
    expect(spread("x", "y")).toBeGreaterThan(spread("x", "x"));
    expect(spread("y", "x")).toBeGreaterThan(spread("y", "y"));
  });

  it("主线圈按匝数定高；没登记匝数时等高", () => {
    const heights = stackGroups(find("main")).map(group => group.h);
    expect(heights).toHaveLength(8);
    expect(heights[0]).toBe(24);
    expect(Math.min(...heights)).toBe(heights[2]);
    expect(new Set(stackGroups(coil("m", "stack", "z")).map(group => group.h)).size).toBe(1);
  });

  it("每个登记的线圈至少在一个视图里看得见，认不出的画法不画", () => {
    for (const item of COILS) expect(coilMarks(item, "side").length + coilMarks(item, "end").length).toBeGreaterThan(0);
    expect(coilMarks(coil("g", "gradient", "z"), "side")).toEqual([]);
  });
});
