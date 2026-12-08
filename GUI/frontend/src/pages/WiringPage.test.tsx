import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import App from "../App";
import { NavigationGuard } from "../components/NavigationGuard";
import type { ExperimentDefinition } from "../types/api";
import type { components } from "../types/openapi";

type WiringResponse = components["schemas"]["WiringResponse"];
type WiringBody = components["schemas"]["WiringBody"];
type WiringPlan = components["schemas"]["WiringPlan"];
type WiringLink = components["schemas"]["WiringLink"];
type Profile = components["schemas"]["DevicePortProfile"];
type Port = components["schemas"]["PhysicalPort"];

const TARGET = "rf-sensitivity-aw";
const port = (id: string, name: string, group = "", modes: string[] = []): Port => ({
  id, name, group, signal_type: "electrical", connector: "BNC", purpose: "", direction: null, selected_mode: null,
  modes: modes.map((mode, index) => ({ id: `${id}-mode-${index}`, name: mode, direction: "inout" as const })),
});
const profile = (id: string, name: string, ports: Port[]): Profile => ({ id, name, model: "测试型号", ports, device_library_id: null });
const profiles = (): Profile[] => [
  profile("source", "测试信号源", [
    port("out", "CH1 Output", "ch1"),
    port("ref", "10 MHz", "参考时钟", ["外部参考时钟", "内部参考时钟"]),
  ]),
  profile("lockin", "测试锁相", [port("v", "V", "Signal Input"), port("aux", "Aux Out 1", "辅助输出")]),
];
const objects = [{ name: "测试线圈", ports: ["驱动输入"], settings: [{ name: "高低档", options: ["高档", "低档"] }] }];
const link = (a: [string, string], b: [string, string], extra: Partial<WiringLink> = {}): WiringLink =>
  ({ a: { device: a[0], port: a[1] }, b: { device: b[0], port: b[1] }, kind: "cable", label: "", ...extra });
const experiment = (id = TARGET, title = "RF 灵敏度（DirectAW）"): ExperimentDefinition => ({
  id, title, archived: false, category: "test", category_label: "测试", family: "rf", variant: "aw", description: "",
  required_devices: [], required_mapping_keys: [], execution_mode: "typed_workflow", acquisition_program: "test",
  analysis_program: null, wiring_notes: [], safety_notes: [], supports_cancel: true, can_analyze: false,
});
const storedDocument = (): WiringResponse => ({
  schema_version: 4,
  fragments: {},
  revision: "wiring-r1",
  objects,
  current: { links: [link(["测试信号源", "ch1 / CH1 Output"], ["测试线圈", "驱动输入"], { label: "驱动" })], settings: [] },
  targets: {
    [TARGET]: {
      links: [link(["测试锁相", "辅助输出 / Aux Out 1"], ["测试线圈", "驱动输入"], { label: "探测" })],
      settings: [{ device: "测试信号源", item: "参考时钟 / 10 MHz", value: "外部参考时钟" }],
    },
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
  const settings = [...new Set([...targetSettings.keys(), ...currentSettings.keys()])]
    .filter(item => currentSettings.get(item) !== targetSettings.get(item))
    .map(item => {
      const [device, ...rest] = item.split("/");
      return {
        device, item: rest.join("/"),
        current_value: currentSettings.get(item) ?? null,
        target_value: targetSettings.get(item) ?? null,
      };
    });
  return {
    remove: removed.filter(item => currentLinks.get(item)!.kind !== "internal").map(item => currentLinks.get(item)!),
    add: added.filter(item => targetLinks.get(item)!.kind !== "internal").map(item => targetLinks.get(item)!),
    keep: [...targetLinks.keys()].filter(item => currentLinks.has(item)).map(item => targetLinks.get(item)!),
    internal_remove: removed.filter(item => currentLinks.get(item)!.kind === "internal").map(item => currentLinks.get(item)!),
    internal_add: added.filter(item => targetLinks.get(item)!.kind === "internal").map(item => targetLinks.get(item)!),
    settings,
  };
}

/** 测试桩：清单按 a 端器件分组，文本形式与服务端一致；仪器一侧的分组规则由后端测试覆盖。 */
function comparisonOf(current: WiringPlan, target: WiringPlan) {
  const diff = diffOf(current, target);
  const groups = new Map<string, Array<Record<string, unknown>>>();
  const push = (device: string, item: Record<string, unknown>) => groups.set(device, [...(groups.get(device) ?? []), item]);
  const linkItem = (action: "remove" | "add", item: WiringLink) => push(item.a.device, {
    id: `${action}|${linkKey(item)}`, action, link: item,
    text: `${action === "remove" ? "拆" : "接"} ${item.a.port} ↔ ${item.b.device} / ${item.b.port}${item.label ? ` · ${item.label}` : ""}`,
  });
  diff.remove.forEach(item => linkItem("remove", item));
  diff.add.forEach(item => linkItem("add", item));
  for (const change of diff.settings) {
    if (change.target_value === null) continue;
    push(change.device, {
      id: `set|${change.device}/${change.item}=${change.target_value}`, action: "set",
      setting: { device: change.device, item: change.item, value: change.target_value },
      text: `设 ${change.item}：${change.current_value ?? "未记录"} → ${change.target_value}`,
    });
  }
  return { diff, checklist: { groups: [...groups].map(([device, items]) => ({ device, items })) } };
}

let stored: WiringResponse;
let experimentList: ExperimentDefinition[];
let readFailure: boolean;
let profilesFailure: boolean;
let experimentsFailure: boolean;
let saveFailure: "" | "conflict" | "invalid";
const requests: Array<{ path: string; method: string; body?: unknown }> = [];
const forbidden: string[] = [];
const response = (body: unknown, status = 200, code?: string) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json", ...(code ? { "X-Error-Code": code } : {}) },
});

beforeEach(() => {
  stored = storedDocument(); experimentList = [experiment()];
  readFailure = false; profilesFailure = false; experimentsFailure = false; saveFailure = "";
  requests.length = 0; forbidden.length = 0; localStorage.clear();
  vi.spyOn(window, "confirm").mockReturnValue(false);
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const path = String(input);
    const method = options?.method ?? "GET";
    const body = options?.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });
    if (path === "/api/health") return response({ status: "ok", hardware_busy: false });
    if (path === "/api/jobs") return response([]);
    if (path === "/api/device-ports") {
      return profilesFailure ? response({ detail: "档案暂不可用" }, 503)
        : response({ schema_version: 1, revision: "ports-r1", devices: profiles(), presets: [] });
    }
    if (path === "/api/experiments") {
      return experimentsFailure ? response({ detail: "实验列表暂不可用" }, 503) : response(experimentList);
    }
    if (path === "/api/wiring" && method === "GET") {
      return readFailure ? response({ detail: "接线存储读取失败" }, 500) : response(stored);
    }
    if (path === "/api/wiring" && method === "PUT") {
      if (saveFailure === "conflict") return response({ detail: "接线清单已被其他编辑更新，请重新载入后保存" }, 409, "revision_conflict");
      if (saveFailure === "invalid") return response({ detail: "接线清单存在未解决的问题，未保存：目标 demo：器件「甲」没有端口「未知端口」。" }, 422);
      const sent = body as WiringBody;
      stored = { ...stored, revision: "wiring-r2", objects: sent.objects, current: sent.current, fragments: sent.fragments, targets: sent.targets, issues: [] };
      return response(stored);
    }
    if (path === "/api/wiring/diff" && method === "POST") {
      const sent = body as { current: WiringPlan; target: WiringPlan };
      return response(comparisonOf(sent.current, sent.target));
    }
    forbidden.push(`${method} ${path}`);
    throw new Error(`禁止的未模拟请求：${method} ${path}`);
  }));
});

afterEach(() => {
  cleanup();
  expect(forbidden).toEqual([]);
  expect(requests.every(item => item.method === "GET"
    || (item.method === "PUT" && item.path === "/api/wiring")
    || (item.method === "POST" && item.path === "/api/wiring/diff"))).toBe(true);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function openPage() {
  const router = createMemoryRouter([{ path: "*", element: <NavigationGuard><App /></NavigationGuard> }],
    { initialEntries: ["/instruments/wiring"] });
  render(<RouterProvider router={router} />);
  await screen.findByRole("heading", { name: "实验接线图", level: 1 }, { timeout: 15000 });
  return router;
}

const portButton = (name: string) => screen.getByRole("button", { name: `连接端口：${name}` });
const canvasLink = (text: string) => screen.getByRole("button", { name: `选择连线：${text}` });
const saveButton = () => screen.getByRole("button", { name: "保存接线清单" });
const openDetails = () => fireEvent.click(screen.getByRole("checkbox", { name: "显示详情" }));
const puts = () => requests.filter(item => item.method === "PUT");
const diffs = () => requests.filter(item => item.method === "POST");
const lastBody = () => puts().at(-1)!.body as WiringBody;

async function ready() {
  await screen.findByRole("group", { name: "接线画布" });
  await waitFor(() => expect(portButton("测试信号源 / ch1 / CH1 Output")).toBeInTheDocument());
}

async function addDevice(name: string) {
  fireEvent.change(screen.getByLabelText("加入器件"), { target: { value: name } });
  fireEvent.click(screen.getByRole("button", { name: "加入画布" }));
  await screen.findByRole("button", { name: `移出画布：${name}` });
}

it("真实路由载入 v3 清单：画布按器件与端口自动布局，读取不写入", async () => {
  await openPage();
  await ready();
  expect(screen.getByRole("button", { name: "当前接线" })).toHaveAttribute("aria-pressed", "true");
  expect(canvasLink("测试信号源 / ch1 / CH1 Output ↔ 测试线圈 / 驱动输入 · 驱动")).toBeInTheDocument();
  // 详情面板默认收起，勾选后才出现。
  expect(screen.queryByRole("heading", { name: /链路文本/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "新建连线" })).not.toBeInTheDocument();
  openDetails();
  expect(screen.getByRole("heading", { name: /链路文本/ })).toBeInTheDocument();
  expect(screen.getByRole("group", { name: "新建连线" })).toBeInTheDocument();
  // v3 没有节点坐标、用途跟随、预检清单与图内器件增删。
  expect(screen.queryByRole("button", { name: "添加空白图内器件" })).not.toBeInTheDocument();
  expect(screen.queryByText(/用途跟随/)).not.toBeInTheDocument();
  expect(screen.queryByText(/预检/)).not.toBeInTheDocument();
  expect(puts()).toEqual([]);
  expect(requests.map(item => item.path)).toEqual(expect.arrayContaining(["/api/wiring", "/api/device-ports", "/api/experiments"]));
});

const CLOCK = "测试信号源 / 参考时钟 / 10 MHz ↔ 测试线圈 / 驱动输入 · 时钟";
const withClockFragment = (): WiringResponse => {
  const document = storedDocument();
  return {
    ...document,
    fragments: { 时钟: { links: [link(["测试信号源", "参考时钟 / 10 MHz"], ["测试线圈", "驱动输入"], { label: "时钟" })], settings: [] } },
    targets: { [TARGET]: { ...document.targets![TARGET], use: ["时钟"] } },
  };
};

it("目标视图展开所用片段：片段连线只读，取消勾选后从画布移除并随保存写入 use", async () => {
  stored = withClockFragment();
  await openPage();
  await ready();
  fireEvent.click(screen.getByRole("button", { name: "实验目标接线" }));
  await waitFor(() => expect(canvasLink(CLOCK)).toBeInTheDocument());
  expect(canvasLink("测试锁相 / 辅助输出 / Aux Out 1 ↔ 测试线圈 / 驱动输入 · 探测")).toBeInTheDocument();
  openDetails();
  fireEvent.click(canvasLink(CLOCK));
  expect(screen.getByText("这条连线来自片段「时钟」，在目标视图里只读。")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "删除所选连线" })).not.toBeInTheDocument();

  const panel = screen.getByRole("group", { name: "使用的片段" });
  fireEvent.click(within(panel).getByRole("checkbox", { name: /时钟/ }));
  await waitFor(() => expect(screen.queryByRole("button", { name: `选择连线：${CLOCK}` })).not.toBeInTheDocument());
  fireEvent.click(saveButton());
  await screen.findByText("接线清单已保存。");
  expect(lastBody().schema_version).toBe(4);
  expect(lastBody().targets?.[TARGET]?.use).toEqual([]);
  expect(lastBody().targets?.[TARGET]?.links).toHaveLength(1);
  expect(Object.keys(lastBody().fragments ?? {})).toEqual(["时钟"]);
});

it("目标视图新建的连线记在本实验独有部分，不改片段", async () => {
  stored = withClockFragment();
  await openPage();
  await ready();
  fireEvent.click(screen.getByRole("button", { name: "实验目标接线" }));
  await waitFor(() => expect(canvasLink(CLOCK)).toBeInTheDocument());
  fireEvent.click(screen.getByRole("checkbox", { name: "显示全部端口" }));
  fireEvent.click(portButton("测试信号源 / ch1 / CH1 Output"));
  fireEvent.click(portButton("测试锁相 / Signal Input / V"));
  fireEvent.click(saveButton());
  await screen.findByText("接线清单已保存。");
  expect(lastBody().targets?.[TARGET]?.links).toHaveLength(2);
  expect(lastBody().fragments?.["时钟"]?.links).toHaveLength(1);
});

it("片段视图可新建片段；被目标使用的片段不能删除，未使用的确认后从草稿删除", async () => {
  stored = withClockFragment();
  vi.mocked(window.confirm).mockReturnValue(true);
  await openPage();
  await ready();
  fireEvent.click(screen.getByRole("button", { name: "片段" }));
  expect(screen.getByRole("combobox", { name: "片段" })).toHaveValue("时钟");
  expect(screen.getByText("使用者：RF 灵敏度（DirectAW）。")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "删除片段" })).toBeDisabled();
  await waitFor(() => expect(canvasLink(CLOCK)).toBeInTheDocument());

  fireEvent.change(screen.getByLabelText("新片段名称"), { target: { value: "温控" } });
  fireEvent.click(screen.getByRole("button", { name: "新建片段" }));
  expect(screen.getByRole("combobox", { name: "片段" })).toHaveValue("温控");
  expect(screen.getByText("使用者：暂无目标使用。")).toBeInTheDocument();
  fireEvent.click(saveButton());
  await screen.findByText("接线清单已保存。");
  expect(Object.keys(lastBody().fragments ?? {})).toEqual(["时钟", "温控"]);

  fireEvent.click(screen.getByRole("button", { name: "删除片段" }));
  expect(window.confirm).toHaveBeenCalledWith("从草稿删除片段「温控」？保存清单后生效。");
  expect(screen.getByRole("combobox", { name: "片段" })).toHaveValue("时钟");
});

it("实验目标接线视图用实验列表标题做下拉，显示目标方案的连线与设置", async () => {
  await openPage();
  await ready();
  fireEvent.click(screen.getByRole("button", { name: "实验目标接线" }));
  expect(await screen.findByRole("combobox", { name: "目标实验" })).toHaveValue(TARGET);
  expect(screen.getByRole("option", { name: "RF 灵敏度（DirectAW）" })).toBeInTheDocument();
  await waitFor(() => expect(canvasLink("测试锁相 / 辅助输出 / Aux Out 1 ↔ 测试线圈 / 驱动输入 · 探测")).toBeInTheDocument());
  openDetails();
  expect(screen.getByLabelText("设置 1 的器件")).toHaveValue("测试信号源");
  expect(screen.getByLabelText("设置 1 的项目")).toHaveValue("参考时钟 / 10 MHz");
  expect(screen.getByLabelText("设置 1 的取值")).toHaveValue("外部参考时钟");
  // 当前接线那条连线不再出现；设置项引用到的端口仍画成端口点。
  expect(screen.queryByRole("button", { name: /^选择连线：测试信号源/ })).not.toBeInTheDocument();
  expect(portButton("测试信号源 / 参考时钟 / 10 MHz")).toBeInTheDocument();
});

it("悬停器件时只高亮与它相连的连线", async () => {
  await openPage();
  await ready();
  fireEvent.click(screen.getByRole("button", { name: "实验目标接线" }));
  const line = await screen.findByRole("button", { name: /选择连线：测试锁相/ });
  const box = document.querySelector('[data-device="测试信号源"]')!;
  fireEvent.mouseOver(box);
  expect(line.getAttribute("class")).toContain("dim");
  fireEvent.mouseOut(box);
  expect(line.getAttribute("class")).not.toContain("dim");
});

it("悬停端口时只高亮它连的线", async () => {
  await openPage();
  await ready();
  fireEvent.click(screen.getByRole("button", { name: "实验目标接线" }));
  const line = await screen.findByRole("button", { name: /选择连线：测试锁相/ });
  // 这个端口只被设置引用、没有连线，悬停它应把无关连线淡化。
  const pin = portButton("测试信号源 / 参考时钟 / 10 MHz");
  fireEvent.mouseOver(pin);
  expect(line.getAttribute("class")).toContain("dim");
  fireEvent.mouseOut(pin);
  expect(line.getAttribute("class")).not.toContain("dim");
});

it("点击两个端口建立连线并写入标签；重复连线拒绝，同一端口再次点击取消", async () => {
  await openPage();
  await ready();
  openDetails();
  await addDevice("测试锁相");
  fireEvent.click(portButton("测试信号源 / ch1 / CH1 Output"));
  expect(screen.getByText("已选端口：测试信号源 / ch1 / CH1 Output")).toBeInTheDocument();
  fireEvent.click(portButton("测试信号源 / ch1 / CH1 Output"));
  expect(screen.queryByText(/已选端口/)).not.toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("新连线标签"), { target: { value: "新增驱动" } });
  fireEvent.click(portButton("测试信号源 / ch1 / CH1 Output"));
  fireEvent.click(portButton("测试锁相 / Signal Input / V"));
  expect(await screen.findByRole("button", { name: "选择连线记录：测试信号源 / ch1 / CH1 Output ↔ 测试锁相 / Signal Input / V · 新增驱动" })).toBeInTheDocument();
  expect(screen.queryByText(/已选端口/)).not.toBeInTheDocument();

  // 同一对端口再连一次被拒绝，且不产生新连线。
  fireEvent.click(portButton("测试锁相 / Signal Input / V"));
  fireEvent.click(portButton("测试信号源 / ch1 / CH1 Output"));
  expect(await screen.findByText(/这条连线已存在/)).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: /^选择连线记录：/ })).toHaveLength(2);

  fireEvent.click(saveButton());
  await screen.findByText("接线清单已保存。");
  const body = lastBody();
  expect(body.schema_version).toBe(4);
  expect(body.base_revision).toBe("wiring-r1");
  expect(body.objects).toEqual(objects);
  expect(body.current.links).toHaveLength(2);
  expect(body.current.links?.[1]).toMatchObject({
    a: { device: "测试信号源", port: "ch1 / CH1 Output" },
    b: { device: "测试锁相", port: "Signal Input / V" },
    kind: "cable", label: "新增驱动",
  });
  // 其他目标原样带回，整份替换。
  expect(Object.keys(body.targets ?? {})).toEqual([TARGET]);
});

it("选中连线可改标签、线缆、备注与类型，跨器件不能改成内部信号，删除后移出草稿", async () => {
  await openPage();
  await ready();
  openDetails();
  fireEvent.click(canvasLink("测试信号源 / ch1 / CH1 Output ↔ 测试线圈 / 驱动输入 · 驱动"));
  const kind = screen.getByLabelText("类型") as HTMLSelectElement;
  expect(kind).toHaveValue("cable");
  expect(within(kind).getByRole("option", { name: "内部信号" })).toBeDisabled();

  fireEvent.change(screen.getByLabelText("连线标签"), { target: { value: "X 磁场" } });
  fireEvent.change(screen.getByLabelText("线缆"), { target: { value: "BNC" } });
  fireEvent.change(screen.getByLabelText("备注"), { target: { value: "短接" } });
  expect(await screen.findByRole("button", { name: "选择连线记录：测试信号源 / ch1 / CH1 Output ↔ 测试线圈 / 驱动输入 · X 磁场 · BNC · 短接" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "删除所选连线" }));
  expect(screen.queryByRole("button", { name: /^选择连线/ })).not.toBeInTheDocument();
  expect(saveButton()).toBeEnabled();
  fireEvent.click(saveButton());
  await screen.findByText("接线清单已保存。");
  expect(lastBody().current.links).toEqual([]);
});

it("同一器件的两个端口可以连成内部信号，且内部信号不能填线缆", async () => {
  await openPage();
  await ready();
  openDetails();
  fireEvent.click(screen.getByRole("checkbox", { name: "显示全部端口" }));
  fireEvent.click(portButton("测试信号源 / ch1 / CH1 Output"));
  fireEvent.click(portButton("测试信号源 / 参考时钟 / 10 MHz"));
  fireEvent.click(screen.getByRole("button", { name: "选择连线记录：测试信号源 / ch1 / CH1 Output ↔ 测试信号源 / 参考时钟 / 10 MHz" }));
  const kind = screen.getByLabelText("类型") as HTMLSelectElement;
  expect(within(kind).getByRole("option", { name: "内部信号" })).toBeEnabled();
  fireEvent.change(kind, { target: { value: "internal" } });
  expect(await screen.findByRole("button", { name: "选择连线记录：测试信号源 / ch1 / CH1 Output → 测试信号源 / 参考时钟 / 10 MHz" })).toBeInTheDocument();
  expect(screen.getByLabelText("线缆")).toBeDisabled();
});

it("设置列表候选项来自端口档案与 objects，新增、修改与删除都写进草稿", async () => {
  await openPage();
  await ready();
  openDetails();
  fireEvent.click(screen.getByRole("button", { name: "添加设置" }));
  const device = await screen.findByLabelText("设置 1 的器件");
  expect(within(device as HTMLSelectElement).getAllByRole("option").map(option => option.textContent))
    .toEqual(["测试信号源", "测试锁相", "测试线圈"]);

  fireEvent.change(device, { target: { value: "测试线圈" } });
  expect(screen.getByLabelText("设置 1 的项目")).toHaveValue("高低档");
  expect(screen.getByLabelText("设置 1 的取值")).toHaveValue("高档");
  fireEvent.change(screen.getByLabelText("设置 1 的取值"), { target: { value: "低档" } });

  // 带模式的端口同样可作为设置项，取值来自端口模式。
  fireEvent.change(screen.getByLabelText("设置 1 的器件"), { target: { value: "测试信号源" } });
  expect(screen.getByLabelText("设置 1 的项目")).toHaveValue("参考时钟 / 10 MHz");
  fireEvent.change(screen.getByLabelText("设置 1 的取值"), { target: { value: "内部参考时钟" } });

  fireEvent.click(saveButton());
  await screen.findByText("接线清单已保存。");
  expect(lastBody().current.settings).toEqual([{ device: "测试信号源", item: "参考时钟 / 10 MHz", value: "内部参考时钟" }]);

  fireEvent.click(screen.getByRole("button", { name: "删除设置 1" }));
  expect(screen.queryByLabelText("设置 1 的器件")).not.toBeInTheDocument();
  expect(saveButton()).toBeEnabled();
});

it("保存失败时如实展示 409 与 422 的服务端 detail，草稿保留且可继续保存", async () => {
  await openPage();
  await ready();
  openDetails();
  await addDevice("测试锁相");
  fireEvent.click(screen.getByRole("checkbox", { name: "显示全部端口" }));
  fireEvent.click(portButton("测试信号源 / 参考时钟 / 10 MHz"));
  fireEvent.click(portButton("测试锁相 / Signal Input / V"));

  saveFailure = "conflict";
  fireEvent.click(saveButton());
  expect(await screen.findByText(/保存失败（修订已过期）：接线清单已被其他编辑更新，请重新载入后保存/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "选择连线记录：测试信号源 / 参考时钟 / 10 MHz ↔ 测试锁相 / Signal Input / V" })).toBeInTheDocument();

  saveFailure = "invalid";
  fireEvent.click(saveButton());
  expect(await screen.findByText(/保存失败（清单存在无法解析的器件、端口或设置）：接线清单存在未解决的问题/)).toBeInTheDocument();
  expect(puts()).toHaveLength(2);
});

it("读取失败时禁止编辑与空保存，明确重新载入后才开放", async () => {
  readFailure = true;
  await openPage();
  expect(await screen.findByText("接线清单读取失败：接线存储读取失败")).toBeInTheDocument();
  expect(saveButton()).toBeDisabled();
  fireEvent.click(saveButton());
  expect(puts()).toEqual([]);

  readFailure = false;
  fireEvent.click(screen.getByRole("button", { name: "重新载入" }));
  await ready();
  expect(saveButton()).toBeDisabled();
  expect(requests.filter(item => item.path === "/api/wiring" && item.method === "GET")).toHaveLength(2);
});

it("服务端 issues 与端口档案降级都如实展示，不清空已载入的清单", async () => {
  stored = { ...stored, issues: ["当前接线：器件「甲」没有端口「未知端口」。"] };
  profilesFailure = true;
  await openPage();
  await ready();
  const issues = await screen.findByRole("region", { name: "服务端提示" });
  expect(within(issues).getByText("当前接线：器件「甲」没有端口「未知端口」。")).toBeInTheDocument();
  expect(screen.getByText("端口档案不可用，未核对仪器端口：档案暂不可用")).toBeInTheDocument();
  expect(portButton("测试信号源 / ch1 / CH1 Output")).toBeInTheDocument();
});

it("差异面板按仪器分组给出当前接线与目标的拆 / 接 / 设清单", async () => {
  await openPage();
  await ready();
  openDetails();
  const panel = await screen.findByRole("region", { name: "当前接线与目标接线的差异" });
  await waitFor(() => expect(within(panel).getByRole("region", { name: "测试锁相" })).toBeInTheDocument());
  const sent = diffs().at(-1)!.body as { current: WiringPlan; target: WiringPlan; objects: unknown[] };
  expect(sent.objects).toEqual(stored.objects);
  expect(sent.current.links?.[0]).toMatchObject({
    a: { device: "测试信号源", port: "ch1 / CH1 Output" }, b: { device: "测试线圈", port: "驱动输入" }, label: "驱动",
  });
  expect(sent.target.links?.[0]).toMatchObject({ a: { device: "测试锁相", port: "辅助输出 / Aux Out 1" }, label: "探测" });
  expect(sent.target.settings).toEqual([{ device: "测试信号源", item: "参考时钟 / 10 MHz", value: "外部参考时钟" }]);
  const source = within(panel).getByRole("region", { name: "测试信号源" });
  expect(source).toHaveTextContent("拆 ch1 / CH1 Output ↔ 测试线圈 / 驱动输入 · 驱动");
  expect(source).toHaveTextContent("设 参考时钟 / 10 MHz：未记录 → 外部参考时钟");
  expect(within(panel).getByRole("region", { name: "测试锁相" })).toHaveTextContent("接 辅助输出 / Aux Out 1 ↔ 测试线圈 / 驱动输入 · 探测");
  expect(within(panel).getByText("拆 1 · 接 1 · 设 1；保持不变 0 条连线")).toBeInTheDocument();

  // 草稿改动后重新比较，不沿用旧结果。
  fireEvent.click(canvasLink("测试信号源 / ch1 / CH1 Output ↔ 测试线圈 / 驱动输入 · 驱动"));
  fireEvent.click(screen.getByRole("button", { name: "删除所选连线" }));
  await waitFor(() => expect(within(panel).getByText("拆 0 · 接 1 · 设 1；保持不变 0 条连线")).toBeInTheDocument());
});

it("未保存修改触发离开守卫，放弃修改后恢复已保存清单", async () => {
  const router = await openPage();
  await ready();
  openDetails();
  fireEvent.click(canvasLink("测试信号源 / ch1 / CH1 Output ↔ 测试线圈 / 驱动输入 · 驱动"));
  fireEvent.click(screen.getByRole("button", { name: "删除所选连线" }));
  expect(saveButton()).toBeEnabled();

  void router.navigate("/instruments");
  await waitFor(() => expect(window.confirm).toHaveBeenCalled());
  expect(screen.getByRole("heading", { name: "实验接线图", level: 1 })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "放弃未保存修改" }));
  expect(await screen.findByRole("button", { name: "选择连线记录：测试信号源 / ch1 / CH1 Output ↔ 测试线圈 / 驱动输入 · 驱动" })).toBeInTheDocument();
  expect(saveButton()).toBeDisabled();
});

it("实验列表降级时目标下拉退回清单内目标，仍可编辑与保存", async () => {
  experimentsFailure = true;
  await openPage();
  await ready();
  fireEvent.click(screen.getByRole("button", { name: "实验目标接线" }));
  expect(await screen.findByText("实验列表不可用：实验列表暂不可用")).toBeInTheDocument();
  expect(screen.getByRole("option", { name: `${TARGET}（清单内目标）` })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", { name: "显示全部端口" }));
  fireEvent.click(portButton("测试锁相 / Signal Input / V"));
  fireEvent.click(portButton("测试线圈 / 驱动输入"));
  fireEvent.click(saveButton());
  await screen.findByText("接线清单已保存。");
  expect(lastBody().targets?.[TARGET]?.links).toHaveLength(2);
});
