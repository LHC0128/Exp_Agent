import { describe, expect, it } from "vitest";

import { buildDiagram, canReassign, coilCard, experimentView, plainText, resistorText, timingLines, triggeredBy, turnsText } from "./classify";
import { BLOCKED, coil, COILS, LABELS, quantity, QUANTITIES } from "./testData";

const byKey = (key: string) => QUANTITIES.find(item => item.key === key)!;
const card = (model: ReturnType<typeof buildDiagram>, id: string) => model.cards.find(item => item.id === id)!;

describe("物理量与线圈在图上的位置", () => {
  it("每个物理量和线圈都有去处，没有图上位置的另列", () => {
    const extra = quantity("Spare_output", "备用输出", "王湾温控 CH1");
    const odd = [coil("grad", "gradient", "z"), coil("bare", null, "x"), coil("main2", "stack", "z")];
    const model = buildDiagram([...QUANTITIES, extra], [...COILS, ...odd]);
    const placed = [...model.cards.flatMap(item => item.rows), ...model.otherQuantities, model.trigger!].map(item => item.key);
    expect(placed.sort()).toEqual([...QUANTITIES, extra].map(item => item.key).sort());
    expect(model.otherQuantities).toEqual([extra]);
    expect(model.coils).toHaveLength(COILS.length);
    expect(Object.fromEntries(model.otherCoils.map(item => [item.coil.id, item.reason])))
      .toEqual({ grad: "不认识的画法 gradient", bare: "没登记画法", main2: "与 主磁场线圈 位置相同" });
  });

  it("卡片标题是所接线圈，线圈颜色跟驱动它的那张卡", () => {
    const model = buildDiagram(QUANTITIES, COILS);
    expect(card(model, "z")).toMatchObject({ title: "Z 向小线圈（14 匝）", notes: [] });
    expect(coilCard(model, COILS.find(item => item.id === "cos-y")!)).toBe("y");
    expect(coilCard(model, COILS.find(item => item.id === "hh-y")!)).toBeUndefined();
  });

  it("激光器归在 Pump 光，Probe 光写明激光器不能程控", () => {
    const model = buildDiagram(QUANTITIES, COILS);
    expect(card(model, "pump").rows.map(item => item.key)).toEqual(["Pump_laser_power", "Pump_modulation", "Time_sequence", "probe_laser"]);
    expect(card(model, "probe")).toMatchObject({ note: "激光器不能程控", notes: [] });
    expect(card(model, "probe").rows.map(item => item.key)).toEqual(["Probe_laser_power"]);
  });

  it("缺映射、没标线圈、线圈没确认都写出来", () => {
    const quantities = [byKey("Y_magnetic_field_AM"), { ...byKey("X_magnetic_field"), coils: [], coil_confirmed: null }, { ...byKey("Z_magnetic_field"), coil_confirmed: false }];
    const model = buildDiagram(quantities, COILS);
    expect(card(model, "main").notes).toEqual(["这套装置没有映射"]);
    expect(card(model, "heat").notes).toEqual(["这套装置没有映射"]);
    expect(card(model, "y").notes).toEqual(["这套装置没有映射"]);
    expect(card(model, "x")).toMatchObject({ title: "X 方向", notes: ["没标接哪个线圈"] });
    expect(card(model, "z").notes).toEqual(["没确认"]);
  });
});

describe("文字", () => {
  it("串联电阻：全登记写数值，部分登记写问号，没登记写明，电流源直驱不写", () => {
    const z = byKey("Z_magnetic_field");
    expect(resistorText(z)).toMatchObject({ text: "50 + 10 + 10 Ω", known: true });
    expect(resistorText({ ...z, loop: { ...z.loop!, series: [{ name: "源阻抗", ohm: 50 }, { name: "阻尼电阻", ohm: null }] } })).toMatchObject({ text: "50 + ? Ω", known: false });
    expect(resistorText(byKey("Y_magnetic_field"))).toMatchObject({ text: "串联电阻未登记", known: false });
    expect(resistorText(byKey("X_magnetic_field"))).toMatchObject({ text: "回路未登记", known: false });
    expect(resistorText(byKey("main_magnetic_field"))).toBeUndefined();
  });

  it("匝数：单值、各组相同、各组不同、导线根数、没登记", () => {
    expect(["z14", "hh-x", "main", "cos-y", "cos-x"].map(id => turnsText(COILS.find(item => item.id === id)!)))
      .toEqual(["14 匝", "2 组，每组 5 匝", "8 组，依次 94 / 44 / 24 / 42 / 42 / 24 / 44 / 94 匝", "12 根", "没登记"]);
  });

  it("触发写来源的短名，时钟写器件名，没有记录时为空", () => {
    expect(timingLines(byKey("Z_magnetic_field"), QUANTITIES)).toEqual(["触发 ← 王湾z CH2", "时钟 ← 独立 10 MHz 时钟源"]);
    expect(timingLines(byKey("X_magnetic_field"), QUANTITIES)).toEqual([]);
    expect(triggeredBy("Time_sequence_2", QUANTITIES).map(item => item.key)).toEqual(["Z_magnetic_field"]);
  });

  it("后端说明里的键、设备编号和代码名换成图上的名字", () => {
    const text = plainText(BLOCKED.errors![0], QUANTITIES);
    expect(text).toContain("当前 Y方向磁场 → MFLI 锁相放大器 输出 1");
    expect(text).not.toMatch(/Y_magnetic_field|mfli_dev|supports_/);
  });
});

describe("所选实验与换端口", () => {
  it("列出用到的物理量，以及缺什么、怎么改", () => {
    const view = experimentView(BLOCKED, QUANTITIES, LABELS);
    expect(view.used.has("Pump_laser_power")).toBe(false);
    expect([...view.gaps]).toEqual([["Y_magnetic_field", { missing: "Burst、任意波", fix: "把 Y方向磁场 改接到一台 DG 通道并更新映射" }]]);
  });

  it("只有信号源通道和锁相信号输出能换端口", () => {
    expect(QUANTITIES.filter(item => !canReassign(item)).map(item => item.key)).toEqual(["main_magnetic_field", "lockin_demod0", "probe_laser"]);
  });
});
