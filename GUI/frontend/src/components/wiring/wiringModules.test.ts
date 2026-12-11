import { describe, expect, it } from "vitest";

import { buildCatalog, portDirection, portLabel, resolvePort, settingItems, settingOptions } from "./wiringCatalog";
import { describeChain } from "./wiringChain";
import { applyChecklistItems, checklistItems, loadTicked, saveTicked } from "./wiringChecklist";
import { expandTarget, fragmentUsers, toggleFragment } from "./wiringFragments";
import { MAX_PER_ROW, channelOf, layoutPlan, toneOf } from "./wiringLayout";
import {
  compareCodePoints, compareNames,
  emptyPlan, emptyTarget, linkKey, linkText, normalizeDraft, normalizePlan, optionalText,
  type DevicePortProfile, type Link, type PhysicalPort, type WiringObject,
} from "./wiringTypes";

const port = (id: string, name: string, group = "", modes: string[] = []): PhysicalPort => ({
  id, name, group, signal_type: "electrical", connector: "BNC", purpose: "",
  direction: null, selected_mode: null,
  modes: modes.map((mode, index) => ({ id: `${id}-mode-${index}`, name: mode, direction: "inout" as const })),
});
const profile = (name: string, ports: PhysicalPort[]): DevicePortProfile =>
  ({ id: `profile-${name}`, name, model: "测试型号", ports, device_library_id: null });
const link = (a: [string, string], b: [string, string], extra: Partial<Link> = {}): Link => ({
  a: { device: a[0], port: a[1] }, b: { device: b[0], port: b[1] },
  kind: "cable", label: "", cable: null, note: null, ...extra,
});

const directions = (map: Record<string, "in" | "out">) =>
  (device: string, port: string) => map[`${device}/${port}`] ?? null;

describe("器件目录", () => {
  const source = profile("测试信号源", [
    port("out", "CH1 Output", "ch1"),
    port("ref", "10 MHz", "参考时钟", ["外部参考时钟", "内部参考时钟"]),
  ]);
  const receiver = profile("测试锁相", [port("v1", "V", "Signal Input"), port("v2", "V", "Aux Input")]);
  const coil: WiringObject = {
    name: "测试线圈", ports: ["驱动输入"],
    settings: [{ name: "高低档", options: ["高档", "低档"] }],
  };

  it("端口写法带分组，器件内唯一的端口名才接受简写", () => {
    const catalog = buildCatalog([source, receiver], []);
    expect(portLabel("参考时钟", "10 MHz")).toBe("参考时钟 / 10 MHz");
    expect(portLabel("", "驱动输入")).toBe("驱动输入");
    expect(catalog.devices["测试信号源"].ports).toEqual(["ch1 / CH1 Output", "参考时钟 / 10 MHz"]);
    expect(resolvePort(catalog, "测试信号源", "CH1 Output")).toBe("ch1 / CH1 Output");
    // 同名端口不提供简写，避免歧义写法被静默接受。
    expect(resolvePort(catalog, "测试锁相", "V")).toBe("V");
    expect(catalog.devices["测试锁相"].ports).toEqual(["Signal Input / V", "Aux Input / V"]);
    expect(catalog.issues).toEqual([]);
  });

  it("设置候选项来自带模式的端口与 objects 声明的设置项", () => {
    const catalog = buildCatalog([source], [coil]);
    expect(settingItems(catalog.devices["测试信号源"])).toEqual(["参考时钟 / 10 MHz"]);
    expect(settingOptions(catalog.devices["测试信号源"], "参考时钟 / 10 MHz")).toEqual(["外部参考时钟", "内部参考时钟"]);
    expect(settingItems(catalog.devices["测试线圈"])).toEqual(["高低档"]);
    expect(settingOptions(catalog.devices["测试线圈"], "高低档")).toEqual(["高档", "低档"]);
    // objects 的端口没有可选模式，不能当作设置项。
    expect(settingOptions(catalog.devices["测试线圈"], "驱动输入")).toEqual([]);
    expect(settingItems(undefined)).toEqual([]);
  });

  it("未建档器件的端口同样只在唯一时接受简写", () => {
    const catalog = buildCatalog([], [{
      name: "示波器", ports: ["通道 / CH3", "通道 / CH4", "A / X", "B / X"], settings: [],
    }]);
    expect(resolvePort(catalog, "示波器", "CH3")).toBe("通道 / CH3");
    expect(resolvePort(catalog, "示波器", "通道 / CH4")).toBe("通道 / CH4");
    expect(resolvePort(catalog, "示波器", "X")).toBe("X");
  });

  it("端口方向取档案记录，方案里选定的模式优先", () => {
    const clock: PhysicalPort = {
      id: "clock", name: "10 MHz", group: "参考时钟", signal_type: "electrical", connector: "BNC", purpose: "",
      direction: "switchable", selected_mode: null,
      modes: [{ id: "external", name: "外部参考时钟", direction: "in" }, { id: "internal", name: "内部参考时钟", direction: "out" }],
    };
    const catalog = buildCatalog([profile("时钟设备", [clock, port("out", "CH1 Output", "ch1")])], [coil]);
    const device = catalog.devices["时钟设备"];
    // 可切换端口未选模式时方向未知。
    expect(portDirection(device, "参考时钟 / 10 MHz", [])).toBeNull();
    expect(portDirection(device, "参考时钟 / 10 MHz", [{ device: "时钟设备", item: "参考时钟 / 10 MHz", value: "外部参考时钟" }])).toBe("in");
    expect(portDirection(device, "10 MHz", [{ device: "时钟设备", item: "10 MHz", value: "内部参考时钟" }])).toBe("out");
    expect(portDirection(device, "ch1 / CH1 Output", [])).toBeNull();
    // 未建档器件没有方向信息。
    expect(portDirection(catalog.devices["测试线圈"], "驱动输入", [])).toBeNull();
  });

  it("器件重名进入提示并保留先出现的一个", () => {
    const catalog = buildCatalog([source, profile("测试信号源", [port("other", "CH2 Output", "ch2")])], [
      { name: "测试信号源", ports: ["重复"], settings: [] },
    ]);
    expect(catalog.issues).toHaveLength(2);
    expect(catalog.devices["测试信号源"].ports).toEqual(["ch1 / CH1 Output", "参考时钟 / 10 MHz"]);
    expect(catalog.order).toEqual(["测试信号源"]);
  });
});

describe("自动布局", () => {
  it("同行连线的端口在左右边，连线走左右边", () => {
    const layout = layoutPlan(
      [{ name: "甲", ports: ["输出"] }, { name: "乙", ports: ["输入"] }],
      [link(["甲", "输出"], ["乙", "输入"], { label: "驱动" })],
    );
    expect(layout.boxes.map(box => box.name)).toEqual(["甲", "乙"]);
    const [first, second] = layout.boxes;
    expect(first.x).toBeLessThan(second.x);
    const from = first.pins.find(pin => pin.side === "right")!;
    const to = second.pins.find(pin => pin.side === "left")!;
    expect(from.port).toBe("输出");
    expect(to.port).toBe("输入");
    expect(layout.links).toHaveLength(1);
    expect(layout.links[0].text).toBe("甲 / 输出 ↔ 乙 / 输入 · 驱动");
    // 右侧器件在左：起点走甲的右边，终点走乙的左边。
    expect(layout.links[0].path.startsWith(`M ${first.x + first.width} ${from.y}`)).toBe(true);
    expect(layout.links[0].path.endsWith(`${second.x} ${to.y}`)).toBe(true);
    expect(layout.width).toBeGreaterThan(second.x + second.width);
    expect(layout.height).toBeGreaterThan(0);
  });

  it("跨行连线的端口画在上下边，连线上下走", () => {
    const layout = layoutPlan(
      [{ name: "源", ports: ["输出"] }, { name: "负载", ports: ["输入"] }],
      [link(["源", "输出"], ["负载", "输入"])],
      directions({ "源/输出": "out", "负载/输入": "in" }),
    );
    const source = layout.boxes.find(box => box.name === "源")!;
    const sink = layout.boxes.find(box => box.name === "负载")!;
    expect(source.pins.map(pin => [pin.side, pin.port])).toEqual([["bottom", "输出"]]);
    expect(sink.pins.map(pin => [pin.side, pin.port])).toEqual([["top", "输入"]]);
    expect(layout.links[0].path.startsWith(`M ${source.pins[0].x} ${source.y + source.height}`)).toBe(true);
    expect(layout.links[0].path.endsWith(`${sink.pins[0].x} ${sink.y}`)).toBe(true);
  });

  it("同一器件的输入方块排在上边、输出方块排在下边，互不重叠", () => {
    const layout = layoutPlan(
      [
        { name: "源", ports: ["ch1 / CH1 Output", "ch2 / CH2 Output"] },
        { name: "甲", ports: ["ch1 / CH1 External", "ch2 / CH2 External"] },
      ],
      [
        link(["源", "ch1 / CH1 Output"], ["甲", "ch1 / CH1 External"]),
        link(["源", "ch2 / CH2 Output"], ["甲", "ch2 / CH2 External"]),
      ],
      directions({
        "源/ch1 / CH1 Output": "out", "源/ch2 / CH2 Output": "out",
        "甲/ch1 / CH1 External": "in", "甲/ch2 / CH2 External": "in",
      }),
    );
    const source = layout.boxes.find(box => box.name === "源")!;
    const sink = layout.boxes.find(box => box.name === "甲")!;
    expect(source.pins.map(pin => pin.side)).toEqual(["bottom", "bottom"]);
    expect(sink.pins.map(pin => pin.side)).toEqual(["top", "top"]);
    const [first, second] = source.pins;
    expect(second.x - first.x).toBeGreaterThanOrEqual(14);
    expect(first.y).toBe(source.y + source.height);
  });

  it("同一端口扇出多条线时收成一条主干加多条分支", () => {
    const layout = layoutPlan(
      [{ name: "hub", ports: ["out"] }, { name: "t1", ports: ["in"] }, { name: "t2", ports: ["in"] }],
      [link(["hub", "out"], ["t1", "in"]), link(["hub", "out"], ["t2", "in"])],
    );
    expect(layout.trunks).toHaveLength(1);
    expect(layout.trunks[0].linkIndexes).toEqual([0, 1]);
    expect(layout.trunks[0].devices).toEqual(["hub", "t1", "t2"]);
    // 分支都从主干末端出发，不再各自从端口拉一根长曲线。
    const junction = layout.trunks[0].path.split(" L ")[1];
    for (const item of layout.links) expect(item.path.startsWith(`M ${junction}`)).toBe(true);
  });

  it("目标分列主干两侧时不束线", () => {
    // 排序后 hub 居中：a-left 在其左、c-right 在其右，主干方向不一致。
    const layout = layoutPlan(
      [{ name: "a-left", ports: ["in"] }, { name: "b-hub", ports: ["out"] }, { name: "c-right", ports: ["in"] }],
      [link(["b-hub", "out"], ["a-left", "in"]), link(["b-hub", "out"], ["c-right", "in"])],
    );
    expect(layout.trunks).toHaveLength(0);
    expect(layout.links).toHaveLength(2);
  });

  it("目标跨行混合时不束线，各自成曲线", () => {
    // 四个器件按名称排序后折成两行：A/B/C 同行，D 在下一行；hub 是 B。
    const layout = layoutPlan(
      [{ name: "A", ports: ["in"] }, { name: "B", ports: ["out"] }, { name: "C", ports: ["in"] }, { name: "D", ports: ["in"] }],
      [link(["B", "out"], ["A", "in"]), link(["B", "out"], ["D", "in"])],
    );
    expect(layout.trunks).toHaveLength(0);
    expect(layout.links).toHaveLength(2);
  });

  it("每行最多三个器件，超出的折到下一行", () => {
    const devices = Array.from({ length: 9 }, (_, index) => ({ name: `器件${index}`, ports: ["端口"] }));
    const layout = layoutPlan(devices, []);
    const perRow = new Map<number, number>();
    for (const box of layout.boxes) perRow.set(box.row, (perRow.get(box.row) ?? 0) + 1);
    expect(Math.max(...perRow.values())).toBe(MAX_PER_ROW);
    expect(perRow.size).toBe(3);
  });

  it("端口方块按分组归类到通道，连线按标签归类到信号类型", () => {
    const layout = layoutPlan(
      [
        { name: "源", ports: ["ch1 / CH1 Output", "参考时钟 / 10 MHz"] },
        { name: "甲", ports: ["ch1 / CH1 External", "参考时钟 / 10 MHz"] },
      ],
      [
        link(["源", "ch1 / CH1 Output"], ["甲", "ch1 / CH1 External"], { label: "X 磁场" }),
        link(["源", "参考时钟 / 10 MHz"], ["甲", "参考时钟 / 10 MHz"], { label: "10 MHz" }),
      ],
      directions({
        "源/ch1 / CH1 Output": "out", "源/参考时钟 / 10 MHz": "out",
        "甲/ch1 / CH1 External": "in", "甲/参考时钟 / 10 MHz": "in",
      }),
    );
    const source = layout.boxes.find(box => box.name === "源")!;
    expect(source.pins.map(pin => pin.channel)).toEqual(["ch1", "clock"]);
    expect(layout.links.map(item => item.tone)).toEqual(["drive", "clock"]);
  });

  it("通道与信号类型的归类规则", () => {
    expect(channelOf("ch1")).toBe("ch1");
    expect(channelOf("参考时钟")).toBe("clock");
    expect(channelOf("辅助输入")).toBe("aux");
    expect(channelOf("")).toBe("other");
    expect(toneOf("10 MHz")).toBe("clock");
    expect(toneOf("共同外触发")).toBe("trigger");
    expect(toneOf("X 磁场")).toBe("drive");
    expect(toneOf("PDB 差分输出 → V")).toBe("sense");
    expect(toneOf("Temp_Switch")).toBe("other");
  });

  it("连线引用到的器件与端口即使没有预先给出也补齐", () => {
    const layout = layoutPlan([], [link(["甲", "输出"], ["乙", "输入"])]);
    expect(layout.boxes.map(box => box.name)).toEqual(["甲", "乙"]);
    expect(layout.boxes.flatMap(box => box.pins.map(pin => pin.port))).toEqual(["输出", "输入"]);
    expect(layout.links).toHaveLength(1);
  });

  it("同一器件的两个端口可以连线，不产生空布局", () => {
    const layout = layoutPlan([{ name: "甲", ports: ["输出", "输入"] }], [link(["甲", "输出"], ["甲", "输入"], { kind: "internal" })]);
    expect(layout.boxes).toHaveLength(1);
    expect(layout.links[0].kind).toBe("internal");
    expect(layout.links[0].path).toContain("C");
  });
});

describe("分段", () => {
  it("只做源的器件在最上段，只做负载的在最下段", () => {
    const layout = layoutPlan(
      [{ name: "源", ports: ["输出"] }, { name: "负载", ports: ["输入"] }],
      [link(["源", "输出"], ["负载", "输入"])],
      directions({ "源/输出": "out", "负载/输入": "in" }),
    );
    const source = layout.boxes.find(box => box.name === "源")!;
    const sink = layout.boxes.find(box => box.name === "负载")!;
    expect(source.band).toBe(0);
    expect(sink.band).toBe(2);
    expect(source.row).toBeLessThan(sink.row);
  });

  it("既接又出的器件落在中间段", () => {
    const layout = layoutPlan(
      [{ name: "源", ports: ["输出"] }, { name: "中", ports: ["输入", "输出"] }, { name: "负载", ports: ["输入"] }],
      [link(["源", "输出"], ["中", "输入"]), link(["中", "输出"], ["负载", "输入"])],
      directions({ "源/输出": "out", "中/输入": "in", "中/输出": "out", "负载/输入": "in" }),
    );
    expect(layout.boxes.find(box => box.name === "源")!.band).toBe(0);
    expect(layout.boxes.find(box => box.name === "中")!.band).toBe(1);
    expect(layout.boxes.find(box => box.name === "负载")!.band).toBe(2);
  });

  it("未建档器件靠对端方向定位：接在输出下游、接在输入上游", () => {
    const layout = layoutPlan(
      [
        { name: "源", ports: ["输出"] }, { name: "线圈", ports: ["驱动"] },
        { name: "锁相", ports: ["输入"] }, { name: "探测器", ports: ["输出"] },
      ],
      [link(["源", "输出"], ["线圈", "驱动"]), link(["探测器", "输出"], ["锁相", "输入"])],
      directions({ "源/输出": "out", "锁相/输入": "in" }),
    );
    expect(layout.boxes.find(box => box.name === "源")!.band).toBe(0);
    expect(layout.boxes.find(box => box.name === "线圈")!.band).toBe(2);
    expect(layout.boxes.find(box => box.name === "探测器")!.band).toBe(0);
    expect(layout.boxes.find(box => box.name === "锁相")!.band).toBe(2);
  });

  it("没有方向信息的器件落到最下段", () => {
    const layout = layoutPlan(
      [{ name: "源", ports: ["输出"] }, { name: "负载", ports: ["输入"] }, { name: "甲", ports: ["端"] }, { name: "乙", ports: ["端"] }],
      [link(["源", "输出"], ["负载", "输入"]), link(["甲", "端"], ["乙", "端"])],
      directions({ "源/输出": "out", "负载/输入": "in" }),
    );
    expect(layout.boxes.find(box => box.name === "甲")!.band).toBe(2);
    expect(layout.boxes.find(box => box.name === "乙")!.band).toBe(2);
  });

  it("最上段按扇出数排序", () => {
    const layout = layoutPlan(
      [
        { name: "少", ports: ["输出"] }, { name: "多", ports: ["输出"] },
        { name: "甲", ports: ["输入"] }, { name: "乙", ports: ["输入"] }, { name: "丙", ports: ["输入"] },
      ],
      [
        link(["少", "输出"], ["甲", "输入"]),
        link(["多", "输出"], ["乙", "输入"]),
        link(["多", "输出"], ["丙", "输入"]),
      ],
      directions({ "少/输出": "out", "多/输出": "out", "甲/输入": "in", "乙/输入": "in", "丙/输入": "in" }),
    );
    const top = layout.boxes.filter(box => box.band === 0).sort((left, right) => left.x - right.x);
    expect(top.map(box => box.name)).toEqual(["多", "少"]);
  });

  it("目标全在下方时主干竖直向下", () => {
    const layout = layoutPlan(
      [{ name: "时钟源", ports: ["输出"] }, { name: "甲", ports: ["输入"] }, { name: "乙", ports: ["输入"] }],
      [link(["时钟源", "输出"], ["甲", "输入"]), link(["时钟源", "输出"], ["乙", "输入"])],
      directions({ "时钟源/输出": "out", "甲/输入": "in", "乙/输入": "in" }),
    );
    expect(layout.trunks).toHaveLength(1);
    const segments = layout.trunks[0].path.split(" L ");
    // 主干从下边端口竖直向下，分支都从主干末端出发。
    expect(segments).toHaveLength(2);
    for (const item of layout.links) expect(item.path.startsWith(`M ${segments[1]}`)).toBe(true);
  });
});

describe("排序不随运行环境语言变化", () => {
  it("器件名固定拼音序、链路文本固定码位序", () => {
    // 拼音 jiǎ < yǐ，码位 U+4E59（乙）< U+7532（甲）：英文环境下默认 localeCompare 会把这条反过来。
    expect(compareNames("甲", "乙")).toBeLessThan(0);
    expect(compareCodePoints("甲", "乙")).toBeGreaterThan(0);
    // 服务端 sorted() 取码位序：探 U+63A2 < 驱 U+9A71，拼音序则相反。
    expect(compareCodePoints("探测", "驱动")).toBeLessThan(0);
    expect(compareNames("驱动", "探测")).toBeLessThan(0);
  });
});

describe("链路文本与模型工具", () => {
  const plan = {
    links: [
      link(["甲", "输出"], ["乙", "输入"], { label: "驱动", cable: "BNC" }),
      link(["乙", "输出"], ["丙", "输入"], { label: "探测" }),
      link(["甲", "内部输出"], ["甲", "内部输入"], { kind: "internal", label: "内部回采" }),
    ],
    settings: [{ device: "乙", item: "参考时钟 / 10 MHz", value: "外部参考时钟" }],
  };

  it("按标签分组列出连线、设置与内部信号", () => {
    expect(describeChain(plan, "目标 demo")).toBe([
      "目标 demo：2 条连线，1 项设置",
      "[探测]",
      "  乙 / 输出 ↔ 丙 / 输入 · 探测",
      "[驱动]",
      "  甲 / 输出 ↔ 乙 / 输入 · 驱动 · BNC",
      "[设置]",
      "  乙 / 参考时钟 / 10 MHz = 外部参考时钟",
      "[内部信号（非线缆）]",
      "  甲 / 内部输出 → 甲 / 内部输入 · 内部回采",
    ].join("\n"));
  });

  it("连线身份与类型相关、两端无序", () => {
    const forward = link(["甲", "输出"], ["乙", "输入"]);
    const reverse = link(["乙", "输入"], ["甲", "输出"]);
    expect(linkKey(forward)).toBe(linkKey(reverse));
    expect(linkKey(forward)).not.toBe(linkKey({ ...forward, kind: "internal" }));
  });

  it("服务端省略的空字段读入后补齐默认值", () => {
    const normalized = normalizePlan({
      links: [{ a: { device: "甲", port: "输出" }, b: { device: "乙", port: "输入" }, kind: "cable" as const, label: "" }],
      settings: [{ device: "乙", item: "档位", value: "高档" }],
    });
    expect(normalized.links[0]).toEqual({
      a: { device: "甲", port: "输出" }, b: { device: "乙", port: "输入" },
      kind: "cable", label: "", cable: null, note: null,
    });
    expect(normalizePlan(null)).toEqual(emptyPlan());
    expect(linkText(normalized.links[0])).toBe("甲 / 输出 ↔ 乙 / 输入");
    expect(optionalText("  ")).toBeNull();
    expect(optionalText(" BNC ")).toBe("BNC");
  });

  it("草稿与已保存清单按同一结构比较", () => {
    const draft = normalizeDraft({
      current: { links: [], settings: [] },
      fragments: { 时钟: { links: [], settings: [] } },
      targets: { demo: { links: [], settings: [] } },
    });
    expect(draft).toEqual({ current: emptyPlan(), fragments: { 时钟: emptyPlan() }, targets: { demo: emptyTarget() } });
  });
});

describe("片段", () => {
  const clock = link(["信号源", "参考时钟 / 10 MHz"], ["时钟源", "10 MHz 输出"], { label: "时钟" });
  const drive = link(["信号源", "ch1 / CH1 Output"], ["线圈", "驱动输入"], { label: "驱动" });
  const pump = link(["光功率", "ch1 / CH1 Output"], ["Noise Eater", "功率设定输入"]);
  const fragments = {
    时钟: { links: [clock], settings: [{ device: "信号源", item: "参考时钟 / 10 MHz", value: "外部参考时钟" }] },
    光功率: { links: [pump], settings: [] },
  };

  it("按 use 顺序展开片段，独有部分在后并记录来源", () => {
    const expanded = expandTarget(fragments, { use: ["光功率", "时钟", "已删除"], links: [drive], settings: [] });
    expect(expanded.plan.links).toEqual([pump, clock, drive]);
    expect(expanded.linkOrigins).toEqual(["光功率", "时钟", null]);
    expect(expanded.settingOrigins).toEqual(["时钟"]);
    expect([expanded.ownLinkOffset, expanded.ownSettingOffset]).toEqual([2, 1]);
  });

  it("勾选片段时 use 跟随片段顺序，不存在的片段名保留给服务端报告", () => {
    const target = { use: ["光功率", "已删除"], links: [], settings: [] };
    expect(toggleFragment(fragments, target, "时钟", true).use).toEqual(["时钟", "光功率", "已删除"]);
    expect(toggleFragment(fragments, target, "光功率", false).use).toEqual(["已删除"]);
    expect(fragmentUsers({ a: target, b: { use: ["时钟"], links: [], settings: [] } }, "光功率")).toEqual(["a"]);
  });
});

describe("拆接清单", () => {
  const coil = link(["信号源", "ch1 / CH1 Output"], ["线圈", "驱动输入"], { label: "驱动" });
  const probe = link(["锁相", "V"], ["线圈", "驱动输入"]);

  it("按勾选项拆线、接线并改写设置，重复接线不重复写入", () => {
    const current = { links: [coil], settings: [{ device: "信号源", item: "档位", value: "高" }] };
    const next = applyChecklistItems(current, [
      { id: "r", action: "remove", text: "拆", link: { ...coil, a: coil.b, b: coil.a } },
      { id: "a", action: "add", text: "接", link: probe },
      { id: "a2", action: "add", text: "接", link: probe },
      { id: "s", action: "set", text: "设", setting: { device: "信号源", item: "档位", value: "低" } },
      { id: "s2", action: "set", text: "设", setting: { device: "线圈", item: "模式", value: "门控" } },
    ]);
    expect(next.links).toEqual([probe]);
    expect(next.settings).toEqual([
      { device: "信号源", item: "档位", value: "低" },
      { device: "线圈", item: "模式", value: "门控" },
    ]);
    expect(current.links).toEqual([coil]);
  });

  it("清单项按分组顺序展开，勾选记忆按目标存取", () => {
    expect(checklistItems({ groups: [
      { device: "甲", items: [{ id: "1", action: "add", text: "接" }] },
      { device: "乙", items: [{ id: "2", action: "set", text: "设" }] },
    ] }).map(item => item.id)).toEqual(["1", "2"]);
    window.localStorage.clear();
    saveTicked("demo", ["1", "2"]);
    expect(loadTicked("demo")).toEqual(["1", "2"]);
    expect(loadTicked("other")).toEqual([]);
    saveTicked("demo", []);
    expect(window.localStorage.getItem("wiring-checklist:demo")).toBeNull();
    window.localStorage.setItem("wiring-checklist:demo", "{bad");
    expect(loadTicked("demo")).toEqual([]);
  });
});
