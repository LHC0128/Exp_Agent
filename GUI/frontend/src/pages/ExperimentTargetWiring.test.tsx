import { useState } from "react";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ExperimentViewTabs, type ExperimentView } from "../components/ExperimentViewTabs";
import { WiringEditor } from "../components/wiring/WiringEditor";
import type { components } from "../types/openapi";

type WiringResponse = components["schemas"]["WiringResponse"];
type WiringBody = components["schemas"]["WiringBody"];
type WiringPlan = components["schemas"]["WiringPlan"];
type WiringLink = components["schemas"]["WiringLink"];
type ExperimentWiringDiff = components["schemas"]["ExperimentWiringDiff"];
type Profile = components["schemas"]["DevicePortProfile"];
type Port = components["schemas"]["PhysicalPort"];

const RF = "rf-sensitivity-aw";
const OTHER = "coil-drive-characterization";
const port = (id: string, name: string, group = "", modes: string[] = []): Port => ({
  id, name, group, signal_type: "electrical", connector: "BNC", purpose: "", direction: null, selected_mode: null,
  modes: modes.map((mode, index) => ({ id: `${id}-mode-${index}`, name: mode, direction: "inout" as const })),
});
const profiles = (): Profile[] => [
  { id: "source", name: "测试信号源", model: "测试型号", device_library_id: null, ports: [port("out", "CH1 Output", "ch1"), port("ref", "10 MHz", "参考时钟", ["外部参考时钟"])] },
  { id: "lockin", name: "测试锁相", model: "测试型号", device_library_id: null, ports: [port("v", "V", "Signal Input")] },
];
const objects = [{ name: "测试线圈", ports: ["驱动输入"], settings: [] }];
const link = (a: [string, string], b: [string, string], extra: Partial<WiringLink> = {}): WiringLink =>
  ({ a: { device: a[0], port: a[1] }, b: { device: b[0], port: b[1] }, kind: "cable", label: "", ...extra });
const storedDocument = (): WiringResponse => ({
  schema_version: 3,
  revision: "wiring-r1",
  objects,
  current: { links: [link(["测试信号源", "ch1 / CH1 Output"], ["测试线圈", "驱动输入"], { label: "驱动" })], settings: [] },
  targets: {
    [RF]: {
      links: [link(["测试锁相", "Signal Input / V"], ["测试线圈", "驱动输入"], { label: "探测" })],
      settings: [{ device: "测试信号源", item: "参考时钟 / 10 MHz", value: "外部参考时钟" }],
    },
    [OTHER]: { links: [link(["测试信号源", "ch1 / CH1 Output"], ["测试锁相", "Signal Input / V"])], settings: [] },
  },
  issues: [],
});

const linkKey = (item: WiringLink) =>
  `${item.kind ?? "cable"}|${[`${item.a.device}/${item.a.port}`, `${item.b.device}/${item.b.port}`].sort().join("|")}`;

/** 与服务端 diff 相同的集合比较：拆 = 当前有目标没有，接 = 目标有当前没有。 */
function diffOf(current: WiringPlan, target: WiringPlan) {
  const currentLinks = new Map((current.links ?? []).map(item => [linkKey(item), item] as const));
  const targetLinks = new Map((target.links ?? []).map(item => [linkKey(item), item] as const));
  const removed = [...currentLinks.keys()].filter(item => !targetLinks.has(item));
  const added = [...targetLinks.keys()].filter(item => !currentLinks.has(item));
  const currentSettings = new Map((current.settings ?? []).map(item => [`${item.device}/${item.item}`, item.value] as const));
  const targetSettings = new Map((target.settings ?? []).map(item => [`${item.device}/${item.item}`, item.value] as const));
  return {
    remove: removed.map(item => currentLinks.get(item)!),
    add: added.map(item => targetLinks.get(item)!),
    keep: [...targetLinks.keys()].filter(item => currentLinks.has(item)).map(item => targetLinks.get(item)!),
    internal_remove: [], internal_add: [],
    settings: [...new Set([...targetSettings.keys(), ...currentSettings.keys()])]
      .filter(item => currentSettings.get(item) !== targetSettings.get(item))
      .map(item => {
        const [device, ...rest] = item.split("/");
        return { device, item: rest.join("/"), current_value: currentSettings.get(item) ?? null, target_value: targetSettings.get(item) ?? null };
      }),
  };
}

let stored: WiringResponse;
let experimentDiff: ExperimentWiringDiff | "missing" | "gone";
const requests: Array<{ path: string; method: string; body?: unknown }> = [];
const forbidden: string[] = [];
const response = (body: unknown, status = 200, code?: string) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json", ...(code ? { "X-Error-Code": code } : {}) },
});

beforeEach(() => {
  stored = storedDocument();
  experimentDiff = { target_id: RF, available: true, diff: diffOf(stored.current, stored.targets![RF]) };
  requests.length = 0; forbidden.length = 0;
  vi.spyOn(window, "confirm").mockReturnValue(false);
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const path = String(input);
    const method = options?.method ?? "GET";
    const body = options?.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });
    if (path === "/api/device-ports") return response({ schema_version: 1, revision: "ports-r1", devices: profiles(), presets: [] });
    if (path === "/api/wiring" && method === "GET") return response(stored);
    if (path === "/api/wiring" && method === "PUT") {
      const sent = body as WiringBody;
      stored = { ...stored, revision: "wiring-r2", objects: sent.objects, current: sent.current, targets: sent.targets, issues: [] };
      return response(stored);
    }
    if (path === `/api/experiments/${RF}/wiring-diff` && method === "GET") {
      if (experimentDiff === "missing") return response({ detail: "实验未登记" }, 404);
      if (experimentDiff === "gone") return response({ detail: "实验已归档，GUI 仅保留卡片" }, 410);
      return response(experimentDiff);
    }
    if (path === "/api/wiring/diff" && method === "POST") {
      const sent = body as { current: WiringPlan; target: WiringPlan };
      return response(diffOf(sent.current, sent.target));
    }
    forbidden.push(`${method} ${path}`);
    throw new Error(`禁止的未模拟请求：${method} ${path}`);
  }));
});

afterEach(() => {
  cleanup();
  expect(forbidden).toEqual([]);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const portButton = (name: string) => screen.getByRole("button", { name: `连接端口：${name}` });
const canvasLink = (text: string) => screen.getByRole("button", { name: `选择连线：${text}` });
const saveButton = () => screen.getByRole("button", { name: "保存接线清单" });
const openDetails = () => fireEvent.click(screen.getByRole("checkbox", { name: "显示详情" }));
const puts = () => requests.filter(item => item.method === "PUT");
const diffs = () => requests.filter(item => item.method === "POST");

async function renderEditor() {
  render(<MemoryRouter><WiringEditor experimentId={RF} experimentTitle="RF 灵敏度（DirectAW）" /></MemoryRouter>);
  await screen.findByRole("heading", { name: "目标接线图", level: 2 });
}

async function readyCanvas() {
  await waitFor(() => expect(screen.getByRole("group", { name: "接线画布" })).toBeInTheDocument());
}

async function addDevice(name: string) {
  fireEvent.change(screen.getByLabelText("加入器件"), { target: { value: name } });
  fireEvent.click(screen.getByRole("button", { name: "加入画布" }));
  await screen.findByRole("button", { name: `移出画布：${name}` });
}

it("实验 Tab 只显示该实验的目标接线，干净状态下差异取自服务端接口且不写配置", async () => {
  await renderEditor();
  await readyCanvas();
  await waitFor(() => expect(canvasLink("测试锁相 / Signal Input / V ↔ 测试线圈 / 驱动输入 · 探测")).toBeInTheDocument());
  // 没有全局视图切换与目标下拉，也不显示当前接线的连线。
  expect(screen.queryByRole("button", { name: "当前接线" })).not.toBeInTheDocument();
  expect(screen.queryByRole("combobox", { name: "目标实验" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^选择连线：测试信号源/ })).not.toBeInTheDocument();

  const panel = screen.getByRole("region", { name: "当前接线与目标接线的差异" });
  await waitFor(() => expect(within(panel).getByText("实验目标与当前接线的差异（服务端）")).toBeInTheDocument());
  expect(within(panel).getByRole("region", { name: "拆" })).toHaveTextContent("测试信号源 / ch1 / CH1 Output ↔ 测试线圈 / 驱动输入 · 驱动");
  expect(within(panel).getByRole("region", { name: "接" })).toHaveTextContent("测试锁相 / Signal Input / V ↔ 测试线圈 / 驱动输入 · 探测");
  expect(diffs()).toEqual([]);
  expect(puts()).toEqual([]);
  expect(requests.map(item => item.path).sort()).toEqual([
    "/api/device-ports", `/api/experiments/${RF}/wiring-diff`, "/api/wiring",
  ]);
});

it("草稿改动后差异改用 POST /api/wiring/diff 比较两份草稿", async () => {
  await renderEditor();
  await readyCanvas();
  openDetails();
  await waitFor(() => expect(canvasLink("测试锁相 / Signal Input / V ↔ 测试线圈 / 驱动输入 · 探测")).toBeInTheDocument());
  fireEvent.click(canvasLink("测试锁相 / Signal Input / V ↔ 测试线圈 / 驱动输入 · 探测"));
  fireEvent.click(screen.getByRole("button", { name: "删除所选连线" }));

  const panel = screen.getByRole("region", { name: "当前接线与目标接线的差异" });
  await waitFor(() => expect(within(panel).getByText("当前接线与目标接线的草稿差异")).toBeInTheDocument());
  await waitFor(() => expect(diffs().length).toBeGreaterThan(0));
  const sent = diffs().at(-1)!.body as { current: WiringPlan; target: WiringPlan };
  expect(sent.target.links).toEqual([]);
  expect(sent.current.links?.[0]).toMatchObject({ a: { device: "测试信号源", port: "ch1 / CH1 Output" } });
  await waitFor(() => expect(within(panel).getByRole("region", { name: "接" })).toHaveTextContent("接（0）"));
});

it("实验未声明目标接线时如实说明原因，不显示画布", async () => {
  experimentDiff = { target_id: null, available: false, reason: "该实验未声明目标接线" };
  await renderEditor();
  expect(await screen.findByText("该实验未声明目标接线")).toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "接线画布" })).not.toBeInTheDocument();
  expect(saveButton()).toBeDisabled();
});

it("目标尚未写入清单时说明原因，仍可编辑并保存建立该目标", async () => {
  experimentDiff = { target_id: "demo", available: false, reason: "接线清单中没有目标 demo" };
  await renderEditor();
  expect(await screen.findByText("接线清单中没有目标 demo")).toBeInTheDocument();
  await readyCanvas();
  await addDevice("测试信号源");
  fireEvent.click(portButton("测试信号源 / ch1 / CH1 Output"));
  fireEvent.click(portButton("测试信号源 / 参考时钟 / 10 MHz"));
  fireEvent.click(saveButton());
  await screen.findByText("接线清单已保存。");
  const body = puts().at(-1)!.body as WiringBody;
  expect(Object.keys(body.targets ?? {})).toEqual([RF, OTHER, "demo"]);
  expect(body.targets?.demo?.links).toHaveLength(1);
});

it("实验接线差异接口不可用时提示并退回实验 ID 作为目标", async () => {
  experimentDiff = "gone";
  await renderEditor();
  expect(await screen.findByText("实验接线差异读取失败：实验已归档，GUI 仅保留卡片")).toBeInTheDocument();
  await readyCanvas();
  // 退回实验 ID 后仍显示清单中同名目标，不清空画布。
  await waitFor(() => expect(canvasLink("测试锁相 / Signal Input / V ↔ 测试线圈 / 驱动输入 · 探测")).toBeInTheDocument());
});

it("保存整份清单后重新读取实验差异，当前接线与其他目标保持不变", async () => {
  await renderEditor();
  await readyCanvas();
  openDetails();
  await waitFor(() => expect(canvasLink("测试锁相 / Signal Input / V ↔ 测试线圈 / 驱动输入 · 探测")).toBeInTheDocument());
  fireEvent.click(canvasLink("测试锁相 / Signal Input / V ↔ 测试线圈 / 驱动输入 · 探测"));
  fireEvent.change(screen.getByLabelText("连线标签"), { target: { value: "PDB 差分输出" } });
  fireEvent.click(saveButton());
  await screen.findByText("接线清单已保存。");
  const body = puts().at(-1)!.body as WiringBody;
  expect(body.base_revision).toBe("wiring-r1");
  expect(body.current.links?.[0]).toMatchObject({ label: "驱动" });
  expect(body.targets?.[RF]?.links?.[0]).toMatchObject({ label: "PDB 差分输出" });
  expect(Object.keys(body.targets ?? {})).toEqual([RF, OTHER]);
  await waitFor(() => expect(requests.filter(item => item.path === `/api/experiments/${RF}/wiring-diff`)).toHaveLength(2));
});

it("切换实验视图不丢草稿，回到目标接线图仍是未保存状态", async () => {
  function Tabs() {
    const [view, setView] = useState<ExperimentView>("target");
    return <>
      <ExperimentViewTabs experimentId={RF} title="RF 灵敏度（DirectAW）" value={view} onChange={setView} />
      <p>当前视图：{view}</p>
    </>;
  }
  render(<MemoryRouter><Tabs /></MemoryRouter>);
  await waitFor(() => expect(canvasLink("测试锁相 / Signal Input / V ↔ 测试线圈 / 驱动输入 · 探测")).toBeInTheDocument());
  await readyCanvas();
  openDetails();
  fireEvent.click(canvasLink("测试锁相 / Signal Input / V ↔ 测试线圈 / 驱动输入 · 探测"));
  fireEvent.click(screen.getByRole("button", { name: "删除所选连线" }));
  expect(saveButton()).toBeEnabled();

  fireEvent.click(screen.getByRole("tab", { name: "运行" }));
  expect(screen.getByText("当前视图：run")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "目标接线图" }));
  await waitFor(() => expect(screen.getByText("当前视图：target")).toBeInTheDocument());
  expect(screen.queryByRole("button", { name: /^选择连线/ })).not.toBeInTheDocument();
  expect(saveButton()).toBeEnabled();
  expect(puts()).toEqual([]);
});
