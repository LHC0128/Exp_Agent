import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { JobActivityProvider } from "../JobActivity";
import { PhysicalMappingsView } from "../instruments/PhysicalMappingsView";
import { WiringEditor } from "../wiring/WiringEditor";
import type { components } from "../../types/openapi";
import { SetupProvider, type SetupRegistry } from "./SetupContext";
import { SetupSwitcher } from "./SetupSwitcher";

type WiringResponse = components["schemas"]["WiringResponse"];
type WiringBody = components["schemas"]["WiringBody"];

let registry: SetupRegistry;
const response = (data: unknown) => new Response(JSON.stringify(data), { headers: { "Content-Type": "application/json" } });
const requests: Array<{ path: string; method: string; body?: unknown }> = [];
const wiringDocument = (): WiringResponse => ({
  schema_version: 4,
  fragments: {},
  revision: "wiring-r1",
  objects: [],
  current: {
    links: [{
      a: { device: "信号源", port: "ch1 / CH1 Output" },
      b: { device: "接收器", port: "Signal Input / V" },
      kind: "cable", label: "驱动",
    }],
    settings: [],
  },
  targets: {},
  issues: [],
});

function renderPage(content: React.ReactNode) {
  return render(<MemoryRouter><JobActivityProvider><SetupProvider><SetupSwitcher />{content}</SetupProvider></JobActivityProvider></MemoryRouter>);
}

beforeEach(() => {
  registry = { revision: "registry-1", active: "a", stored: true, setups: [{ id: "a", label: "装置甲", archived: false }, { id: "b", label: "装置乙", archived: false }] };
  requests.length = 0;
  vi.spyOn(window, "confirm").mockReturnValue(true);
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const path = String(input); const method = options?.method ?? "GET";
    const body = options?.body ? JSON.parse(String(options.body)) : undefined;
    requests.push({ path, method, body });
    if (path === "/api/health") return response({ status: "ok", hardware_busy: false });
    if (path === "/api/jobs") return response([]);
    if (path === "/api/setups" && method === "GET") return response(registry);
    if (path === "/api/setups/active" && method === "PUT") {
      registry = { ...registry, revision: `${registry.revision}-next`, active: JSON.parse(String(options?.body)).setup_id }; return response(registry);
    }
    if (path === "/api/device-ports") return response({ schema_version: 1, revision: "ports", devices: [], presets: [] });
    if (path === "/api/experiments") return response([]);
    if (path === "/api/wiring" && method === "GET") return response(wiringDocument());
    if (path === "/api/wiring" && method === "PUT") {
      const sent = body as WiringBody;
      return response({ ...wiringDocument(), objects: sent.objects, current: sent.current, fragments: sent.fragments, targets: sent.targets, revision: "wiring-r2" });
    }
    if (path === "/api/device-library") return response({ schema_version: 1, revision: "library", network_resources: [], devices: {} });
    if (path === "/api/physical-mappings") return response({ schema_version: 2, revision: "mapping", mapping: {}, constraints: { colocation_groups: {}, shared_channel_groups: {} }, setup_id: registry.active, setup_label: registry.setups.find(setup => setup.id === registry.active)!.label });
    throw new Error(`未预期的接口：${method} ${path}`);
  }));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

async function switchTo(label = "装置乙") {
  fireEvent.click(await screen.findByRole("button", { name: /当前装置：/ }));
  fireEvent.click(await screen.findByRole("button", { name: label }));
  await screen.findByRole("button", { name: new RegExp(`当前装置：${label}`) });
}
const wiringReads = () => requests.filter(item => item.path === "/api/wiring" && item.method === "GET");
const wiringWrites = () => requests.filter(item => item.path === "/api/wiring" && item.method === "PUT");
const canvasLink = () => screen.getByRole("button", { name: "选择连线：信号源 / ch1 / CH1 Output ↔ 接收器 / Signal Input / V · 驱动" });

it("物理量映射标注响应装置，切换后按 epoch 重载", async () => {
  renderPage(<PhysicalMappingsView />);
  expect(await screen.findByText("正在编辑：装置甲")).toBeInTheDocument();
  await switchTo();
  expect(await screen.findByText("正在编辑：装置乙")).toBeInTheDocument();
  expect(requests.filter(item => item.path === "/api/physical-mappings")).toHaveLength(2);
});

it("接线清单不随装置切换重载，切换后仍是同一份清单", async () => {
  renderPage(<WiringEditor />);
  await waitFor(() => expect(canvasLink()).toBeInTheDocument());
  await switchTo();
  expect(wiringReads()).toHaveLength(1);
  expect(canvasLink()).toBeInTheDocument();
});

it("装置切换保留接线草稿并可继续保存，保存体不含装置身份", async () => {
  renderPage(<WiringEditor />);
  await waitFor(() => expect(canvasLink()).toBeInTheDocument());
  // 连线编辑在详情面板里，面板默认收起。
  fireEvent.click(screen.getByRole("checkbox", { name: "显示详情" }));
  fireEvent.click(canvasLink());
  fireEvent.click(screen.getByRole("button", { name: "删除所选连线" }));
  expect(screen.queryByRole("button", { name: /^选择连线/ })).not.toBeInTheDocument();

  await switchTo();
  // 草稿跨装置保留：不重新读取、不提示装置不一致、不禁用保存。
  expect(wiringReads()).toHaveLength(1);
  expect(screen.queryByText(/已切换装置/)).not.toBeInTheDocument();
  const save = screen.getByRole("button", { name: "保存接线清单" });
  expect(save).toBeEnabled();

  fireEvent.click(save);
  await screen.findByText("接线清单已保存。");
  expect(wiringWrites()).toHaveLength(1);
  const body = wiringWrites()[0].body as WiringBody;
  expect(Object.keys(body).sort()).toEqual(["base_revision", "current", "fragments", "objects", "schema_version", "targets"]);
  expect(body.base_revision).toBe("wiring-r1");
  expect(body.current.links).toEqual([]);
});
