import { useState } from "react";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { components } from "../../types/openapi";
import { ExperimentViewTabs, type ExperimentView } from "../ExperimentViewTabs";
import { ExperimentWiringChecklist } from "./ExperimentWiringChecklist";

type WiringResponse = components["schemas"]["WiringResponse"];
type WiringBody = components["schemas"]["WiringBody"];
type WiringLink = components["schemas"]["WiringLink"];
type ExperimentWiringDiff = components["schemas"]["ExperimentWiringDiff"];

const RF = "rf-sensitivity-aw";
const STORAGE = `wiring-checklist:${RF}`;
const link = (a: [string, string], b: [string, string], extra: Partial<WiringLink> = {}): WiringLink =>
  ({ a: { device: a[0], port: a[1] }, b: { device: b[0], port: b[1] }, kind: "cable", label: "", ...extra });
const drive = link(["信号源", "ch1 / CH1 Output"], ["线圈", "驱动输入"], { label: "驱动" });
const probe = link(["锁相", "Signal Input / V"], ["线圈", "驱动输入"], { label: "探测" });
const kept = link(["信号源", "ch2 / CH2 Output"], ["锁相", "Aux Input / 1"]);
const clock = { device: "信号源", item: "参考时钟 / 10 MHz", value: "外部参考时钟" };

const document = (): WiringResponse => ({
  schema_version: 4, revision: "wiring-r1", objects: [{ name: "线圈", ports: ["驱动输入"], settings: [] }],
  fragments: { 时钟: { links: [], settings: [clock] } },
  current: { confirmed_on: "2026-12-18", links: [drive, kept], settings: [] },
  targets: { [RF]: { use: ["时钟"], links: [probe, kept], settings: [] } },
  issues: [],
});
const pending = (): ExperimentWiringDiff => ({
  target_id: RF, available: true,
  diff: { remove: [drive], add: [probe], keep: [kept], internal_remove: [],
    internal_add: [link(["锁相", "Demod0 Y"], ["锁相", "AuxOut2"], { kind: "internal" })],
    settings: [{ device: "信号源", item: clock.item, current_value: null, target_value: clock.value }] },
  checklist: { groups: [
    { device: "信号源", items: [
      { id: "remove-drive", action: "remove", text: "拆 ch1 / CH1 Output ↔ 线圈 / 驱动输入 · 驱动", link: drive },
      { id: "set-clock", action: "set", text: "设 参考时钟 / 10 MHz：未记录 → 外部参考时钟", setting: clock },
    ] },
    { device: "锁相", items: [{ id: "add-probe", action: "add", text: "接 Signal Input / V ↔ 线圈 / 驱动输入 · 探测", link: probe }] },
  ] },
});
const satisfied = (): ExperimentWiringDiff => ({
  target_id: RF, available: true, diff: { remove: [], add: [], keep: [probe, kept], internal_remove: [], internal_add: [], settings: [] },
  checklist: { groups: [] },
});

let wiring: WiringResponse;
let comparison: ExperimentWiringDiff;
let putFailure: { status: number; detail: string } | undefined;
let diffFailure: string | undefined;
const requests: Array<{ path: string; method: string; body?: unknown }> = [];
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  wiring = document(); comparison = pending(); putFailure = undefined; diffFailure = undefined;
  requests.length = 0;
  window.localStorage.clear();
  vi.spyOn(window, "confirm").mockReturnValue(true);
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const path = String(input);
    const method = options?.method ?? "GET";
    const body = options?.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });
    if (path === "/api/wiring" && method === "GET") return response(wiring);
    if (path === "/api/wiring" && method === "PUT") {
      if (putFailure) return response({ detail: putFailure.detail }, putFailure.status);
      wiring = { ...wiring, revision: "wiring-r2", current: (body as WiringBody).current };
      comparison = satisfied();
      return response(wiring);
    }
    if (path === `/api/experiments/${RF}/wiring-diff`) return diffFailure ? response({ detail: diffFailure }, 500) : response(comparison);
    throw new Error(`未预期的请求：${method} ${path}`);
  }));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const puts = () => requests.filter(item => item.method === "PUT");
const tick = (name: string) => fireEvent.click(screen.getByRole("checkbox", { name }));
const apply = (count: number) => screen.getByRole("button", { name: `把已勾选的 ${count} 项写入当前接线` });
async function show() {
  render(<MemoryRouter><ExperimentWiringChecklist experimentId={RF} /></MemoryRouter>);
  await screen.findByRole("region", { name: "要拆" });
}

it("按要拆、要接、要设置列出步骤，内部信号变化只列出、不可勾选，读取不写配置", async () => {
  await show();
  expect(screen.getByText("要拆 1 · 要接 1 · 要设置 1")).toBeInTheDocument();
  expect(screen.getByRole("region", { name: "要拆" })).toHaveTextContent("信号源：拆 ch1 / CH1 Output ↔ 线圈 / 驱动输入 · 驱动");
  expect(screen.getByRole("region", { name: "要接" })).toHaveTextContent("锁相：接 Signal Input / V ↔ 线圈 / 驱动输入 · 探测");
  expect(screen.getByRole("region", { name: "要设置" })).toHaveTextContent("信号源：设 参考时钟 / 10 MHz：未记录 → 外部参考时钟");
  const internal = screen.getByRole("region", { name: "内部信号变化" });
  expect(internal).toHaveTextContent("新增 锁相 / Demod0 Y → 锁相 / AuxOut2");
  expect(within(internal).queryByRole("checkbox")).not.toBeInTheDocument();
  expect(apply(0)).toBeDisabled();
  expect(screen.getByRole("link", { name: "装置拓扑" })).toHaveAttribute("href", "/topology");
  expect(requests.map(item => `${item.method} ${item.path}`)).toEqual(["GET /api/wiring", `GET /api/experiments/${RF}/wiring-diff`]);
});

it("勾选的步骤写入当前接线，未勾选项、片段与目标原样保存，随后重新读取清单并清除勾选记忆", async () => {
  await show();
  tick("信号源：拆 ch1 / CH1 Output ↔ 线圈 / 驱动输入 · 驱动");
  tick("锁相：接 Signal Input / V ↔ 线圈 / 驱动输入 · 探测");
  expect(JSON.parse(window.localStorage.getItem(STORAGE) ?? "[]")).toEqual(["remove-drive", "add-probe"]);

  fireEvent.click(apply(2));
  expect(await screen.findByText("当前接线已满足目标，无需改动。")).toBeInTheDocument();
  expect(screen.getByText("已把 2 项写入当前接线。")).toBeInTheDocument();
  expect(window.confirm).toHaveBeenCalledWith("把已勾选的 2 项写入当前接线并保存？未勾选的项保持原样。");
  expect(puts()).toHaveLength(1);
  const original = document();
  expect(puts()[0].body).toEqual({
    schema_version: 4, base_revision: "wiring-r1", objects: original.objects, fragments: original.fragments,
    // 确认日期不随请求发送，由服务端按接线是否改动决定。
    current: { links: [kept, probe], settings: [] }, targets: original.targets,
  });
  expect(window.localStorage.getItem(STORAGE)).toBeNull();
});

it("取消确认时不写入，勾选保留", async () => {
  vi.mocked(window.confirm).mockReturnValue(false);
  await show();
  tick("信号源：设 参考时钟 / 10 MHz：未记录 → 外部参考时钟");
  fireEvent.click(apply(1));
  expect(window.confirm).toHaveBeenCalled();
  expect(puts()).toEqual([]);
  expect(apply(1)).toBeEnabled();
});

it.each([
  [409, "接线清单已被其他编辑更新，请重新加载后保存", "写入失败（修订已过期）：接线清单已被其他编辑更新，请重新加载后保存"],
  [422, "当前接线无法解析", "写入失败（接线记录里有无法解析的器件、端口或设置）：当前接线无法解析"],
  [500, "磁盘已满", "写入失败：磁盘已满"],
])("写入被拒（%s）时说明原因并保留勾选，重新读取后可再写", async (status, detail, text) => {
  putFailure = { status, detail };
  await show();
  tick("锁相：接 Signal Input / V ↔ 线圈 / 驱动输入 · 探测");
  fireEvent.click(apply(1));
  expect(await screen.findByRole("alert")).toHaveTextContent(text);
  expect(JSON.parse(window.localStorage.getItem(STORAGE) ?? "[]")).toEqual(["add-probe"]);

  wiring = { ...wiring, revision: "wiring-r9" }; putFailure = undefined;
  fireEvent.click(screen.getByRole("button", { name: "重新读取" }));
  await waitFor(() => expect(apply(1)).toBeEnabled());
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  fireEvent.click(apply(1));
  await screen.findByText("已把 1 项写入当前接线。");
  expect((puts().at(-1)!.body as WiringBody).base_revision).toBe("wiring-r9");
});

it("写入成功但清单重新读取失败时两件事都说明，不再显示旧清单", async () => {
  await show();
  tick("锁相：接 Signal Input / V ↔ 线圈 / 驱动输入 · 探测");
  diffFailure = "后端忙";
  fireEvent.click(apply(1));
  expect(await screen.findByRole("alert")).toHaveTextContent("接线清单读取失败：后端忙");
  expect(screen.getByText("已把 1 项写入当前接线。")).toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
});

it("目标尚未写入接线清单时显示服务端给出的原因", async () => {
  comparison = { target_id: RF, available: false, reason: `接线清单中没有目标 ${RF}` };
  render(<MemoryRouter><ExperimentWiringChecklist experimentId={RF} /></MemoryRouter>);
  expect(await screen.findByText(`接线清单中没有目标 ${RF}`)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /写入当前接线/ })).not.toBeInTheDocument();
});

it("接线记录本身有未解决的问题时提前说明不能写入", async () => {
  wiring = { ...wiring, issues: ["当前接线引用了未知器件「旧功放」"] };
  await show();
  expect(screen.getByRole("alert")).toHaveTextContent("修正前不能写入：当前接线引用了未知器件「旧功放」");
});

function Tabs({ wiringTarget }: { wiringTarget?: string | null }) {
  const [view, setView] = useState<ExperimentView>("run");
  return <MemoryRouter><ExperimentViewTabs experimentId={RF} wiringTarget={wiringTarget} value={view} onChange={setView} /></MemoryRouter>;
}

it("声明了目标接线的实验才有「接线清单」，首次打开时读取，切走再回来保留勾选", async () => {
  render(<Tabs wiringTarget={RF} />);
  expect(screen.getAllByRole("tab").map(tab => tab.textContent)).toEqual(["运行", "历史", "接线清单"]);
  expect(requests).toEqual([]);
  fireEvent.click(screen.getByRole("tab", { name: "接线清单" }));
  await screen.findByRole("region", { name: "要拆" });
  expect(screen.getByRole("tabpanel", { name: "接线清单" })).toBeVisible();
  tick("锁相：接 Signal Input / V ↔ 线圈 / 驱动输入 · 探测");
  fireEvent.click(screen.getByRole("tab", { name: "运行" }));
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "接线清单" }));
  expect(apply(1)).toBeEnabled();
  expect(requests).toHaveLength(2);
});

it("没有目标接线的实验不显示该 Tab，也不读取接线", () => {
  render(<Tabs wiringTarget={null} />);
  expect(screen.getAllByRole("tab").map(tab => tab.textContent)).toEqual(["运行", "历史"]);
  expect(requests).toEqual([]);
});
