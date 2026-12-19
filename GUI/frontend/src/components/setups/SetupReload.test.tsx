import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { JobActivityProvider } from "../JobActivity";
import { PhysicalMappingsView } from "../instruments/PhysicalMappingsView";
import { SetupProvider, type SetupRegistry } from "./SetupContext";
import { SetupSwitcher } from "./SetupSwitcher";

let registry: SetupRegistry;
const response = (data: unknown) => new Response(JSON.stringify(data), { headers: { "Content-Type": "application/json" } });
const requests: Array<{ path: string; method: string }> = [];

function renderPage(content: React.ReactNode) {
  return render(<MemoryRouter><JobActivityProvider><SetupProvider><SetupSwitcher />{content}</SetupProvider></JobActivityProvider></MemoryRouter>);
}

beforeEach(() => {
  registry = { revision: "registry-1", active: "a", stored: true, setups: [{ id: "a", label: "装置甲", archived: false }, { id: "b", label: "装置乙", archived: false }] };
  requests.length = 0;
  vi.spyOn(window, "confirm").mockReturnValue(true);
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const path = String(input); const method = options?.method ?? "GET";
    requests.push({ path, method });
    if (path === "/api/health") return response({ status: "ok", hardware_busy: false });
    if (path === "/api/jobs") return response([]);
    if (path === "/api/setups" && method === "GET") return response(registry);
    if (path === "/api/setups/active" && method === "PUT") {
      registry = { ...registry, revision: `${registry.revision}-next`, active: JSON.parse(String(options?.body)).setup_id }; return response(registry);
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

it("物理量映射标注响应装置，切换后按 epoch 重载", async () => {
  renderPage(<PhysicalMappingsView />);
  expect(await screen.findByText("正在编辑：装置甲")).toBeInTheDocument();
  await switchTo();
  expect(await screen.findByText("正在编辑：装置乙")).toBeInTheDocument();
  expect(requests.filter(item => item.path === "/api/physical-mappings")).toHaveLength(2);
});
