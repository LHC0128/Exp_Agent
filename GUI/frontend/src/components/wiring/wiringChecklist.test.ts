import { beforeEach, expect, it } from "vitest";

import { applyChecklistItems, checklistSections, internalLinkText, linkKey, loadTicked, saveTicked, type WiringLink } from "./wiringChecklist";

const link = (a: [string, string], b: [string, string], extra: Partial<WiringLink> = {}): WiringLink => ({
  a: { device: a[0], port: a[1] }, b: { device: b[0], port: b[1] }, kind: "cable", label: "", ...extra,
});
const coil = link(["信号源", "ch1 / CH1 Output"], ["线圈", "驱动输入"], { label: "驱动" });
const probe = link(["锁相", "V"], ["线圈", "驱动输入"]);

beforeEach(() => window.localStorage.clear());

it("清单按先拆、再接、后设置分段，段内保持仪器顺序，空段不列", () => {
  const sections = checklistSections({ groups: [
    { device: "甲", items: [{ id: "1", action: "add", text: "接" }, { id: "2", action: "set", text: "设" }] },
    { device: "乙", items: [{ id: "3", action: "add", text: "接" }] },
  ] });
  expect(sections.map(section => [section.title, section.steps.map(step => `${step.device}${step.item.id}`)]))
    .toEqual([["要接", ["甲1", "乙3"]], ["要设置", ["甲2"]]]);
  expect(checklistSections({})).toEqual([]);
});

it("连线身份两端无序，与类型相关", () => {
  expect(linkKey(coil)).toBe(linkKey({ ...coil, a: coil.b, b: coil.a }));
  expect(linkKey(coil)).not.toBe(linkKey({ ...coil, kind: "internal" }));
});

it("按勾选项拆线、接线并改写设置，重复接线不重复写入，不改动传入的当前接线", () => {
  const current = { links: [coil], settings: [{ device: "信号源", item: "档位", value: "高" }] };
  const next = applyChecklistItems(current, [
    { id: "r", action: "remove", text: "拆", link: { ...coil, a: coil.b, b: coil.a } },
    { id: "a", action: "add", text: "接", link: probe },
    { id: "a2", action: "add", text: "接", link: probe },
    { id: "s", action: "set", text: "设", setting: { device: "信号源", item: "档位", value: "低" } },
    { id: "s2", action: "set", text: "设", setting: { device: "线圈", item: "模式", value: "门控" } },
  ]);
  expect(next).toEqual({
    links: [probe],
    settings: [{ device: "信号源", item: "档位", value: "低" }, { device: "线圈", item: "模式", value: "门控" }],
  });
  expect(current).toEqual({ links: [coil], settings: [{ device: "信号源", item: "档位", value: "高" }] });
});

it("内部信号文本与服务端写法一致", () => {
  expect(internalLinkText(link(["锁相", "Demod0 Y"], ["锁相", "AuxOut2"], { kind: "internal", label: "回采" })))
    .toBe("锁相 / Demod0 Y → 锁相 / AuxOut2 · 回采");
});

it("勾选记忆按目标存取，清空即删除，损坏内容按没有勾选处理", () => {
  saveTicked("demo", ["1", "2"]);
  expect(loadTicked("demo")).toEqual(["1", "2"]);
  expect(loadTicked("other")).toEqual([]);
  saveTicked("demo", []);
  expect(window.localStorage.getItem("wiring-checklist:demo")).toBeNull();
  window.localStorage.setItem("wiring-checklist:demo", "{bad");
  expect(loadTicked("demo")).toEqual([]);
});
