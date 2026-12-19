import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { api } from "../api";
import type { XYSession } from "../components/workflow/WorkflowPanel";
import { ExperimentPage } from "./ExperimentPage";

vi.mock("../api", () => ({ api: vi.fn() }));
vi.mock("../components/JobActivity", () => ({ useJobActivity: () => ({ hardwareBusy: false, activeJobs: [] }) }));
vi.mock("../components/JobView", () => ({ JobView: () => null }));

const ID = "mx-rf-amplitude-sensitivity-scan";
const TITLE = "Mx 射频幅度与相位灵敏度扫描";
const BASE = "/api/experiments/" + ID;
const fields = [
  { name: "RUN_TAG", label: "运行标签", type: "string", default: "rf_scan", group: "basic" },
  { name: "MODE", label: "测量模式", type: "string", default: "paired", group: "basic",
    options: ["standard", "sine", "paired"].map(value => ({ value, label: value })) },
];
const acquisition = ["参数与安全预检", "设备连接", "逐点双构型测量", "安全结束"].map((title, i) => ({
  id: `A0${i + 1}`, title, group: "采集", dependencies: i && i < 3 ? [`A0${i}`] : [],
  parameters: i === 0 ? ["RUN_TAG", "MODE"] : [], artifacts: [], quality_gates: [],
  display_parameters: i === 0 ? ["RUN_TAG", "MODE"] : [],
}));
const flow = {
  acquisition, run_step_id: "A03", finish_step_id: "A04", diagram_url: BASE + "/workflow/diagram",
  analysis: [{ id: "B01", title: "扫描汇总", group: "分析", dependencies: [], parameters: [], display_parameters: [], artifacts: [] }],
  parameter_impacts: { acquisition: { MODE: ["A01", "A02", "A03"] }, analysis: {} },
};
const parameters = Object.fromEntries(fields.map(field => [field.name, field.default]));
const history = { run_id: "1127_history", timestamp: "1127", run_tag: "history", completion_status: "completed" };
const summaryUrl = BASE + "/runs/" + history.run_id + "/summary";
const results = ["results/summary.json", "results/comparison.png", "results/voltage.png",
  "results/gain.png", "results/spectra.png"];
const artifacts = Object.fromEntries(results.map(name => [name, BASE + "/runs/" + history.run_id + "/files/" + name + "?v=1"]));
const sessionId = "mx-scan-session";
const jobId = "mx-scan-job";
const sessionUrl = BASE + "/sessions/" + sessionId;
const mockApi = vi.mocked(api);
const steps = (selected: string[] = []): XYSession["steps"] => Object.fromEntries(flow.acquisition.map(stage => [
  stage.id, { status: selected.includes(stage.id) ? "completed" : "pending", error: "" },
]));
const acquisitionLabel = (id: string) => id + " " + flow.acquisition.find(stage => stage.id === id)!.title;
const sentBodies = (url: string, method: string) => mockApi.mock.calls
  .filter(([path, options]) => path === url && options?.method === method)
  .map(([, options]) => JSON.parse(String(options?.body)));
const page = () => render(<MemoryRouter initialEntries={["/experiments/" + ID]}>
  <Routes><Route path="/experiments/:experimentId" element={<ExperimentPage />} /></Routes>
</MemoryRouter>);

let session: XYSession | null;
let preflightOk: boolean;

async function response(url: string, options?: RequestInit): Promise<unknown> {
  if (url === BASE) return { id: ID, title: TITLE, description: "标准与正弦控制幅度扫描", wiring_notes: [] };
  if (url === BASE + "/schema") return { fields, parameter_layout_saved: false };
  if (url === BASE + "/workflow") return flow;
  if (url === BASE + "/sessions/active") return session;
  if (url === "/api/jobs") return [];
  if (url === "/api/jobs/" + jobId) return { id: jobId, kind: "session:" + ID, status: "running", events: [] };
  if (url === BASE + "/sessions" && options?.method === "POST") {
    return session = {
      session_id: sessionId, job_id: jobId, status: "waiting", revision: 0, parameters,
      pending_request: null, steps: steps(), output_source: "替身会话", demod_mode: "unknown",
    };
  }
  if (url === sessionUrl + "/steps" && options?.method === "POST" && session) {
    const { step_ids: ids } = JSON.parse(String(options.body)) as { step_ids: string[] };
    if (ids.length === 1 && ids[0] === "A03") throw new Error("缺少前置模块：A02");
    return session = { ...session, steps: steps(ids), revision: session.revision + 1 };
  }
  if (url === sessionUrl + "/finish" && options?.method === "POST" && session) {
    const done = flow.acquisition.filter(stage => stage.id !== flow.finish_step_id).map(stage => stage.id);
    return session = { ...session, status: "closed", steps: steps(done), revision: session.revision + 1 };
  }
  if (url.startsWith(BASE + "/runs?")) return { runs: [history], total: 1 };
  if (url === summaryUrl) return {
    ...history, analysis_status: "completed", analysis_error: "", parameters: { ...parameters, RUN_TAG: history.run_tag }, artifacts,
  };
  if (url === BASE + "/derive") return { ok: true, values: { main_field_current_ma: 0.4311, z_ctrl_peak_v: 0.025 } };
  if (url === BASE + "/preflight" && options?.method === "POST") {
    return { ok: preflightOk, errors: preflightOk ? [] : ["射频幅扫 预检未通过"] };
  }
  throw new Error("未模拟接口：" + url);
}

beforeEach(() => {
  session = null;
  preflightOk = true;
  mockApi.mockReset();
  mockApi.mockImplementation(async (url, options) => await response(url, options) as never);
});
afterEach(cleanup);

it("从双构型射频幅扫 路由勾选并执行分步会话，结束会话不触发额外测量", async () => {
  page();
  expect(await screen.findByRole("heading", { level: 1, name: TITLE })).toBeVisible();
  expect(screen.getByRole("tab", { name: "运行" })).toHaveAttribute("aria-selected", "true");
  expect(screen.queryByRole("tab", { name: "接线清单" })).not.toBeInTheDocument();
  const workflow = within(await screen.findByRole("region", { name: "交互实验流程图" }));
  expect(await workflow.findByRole("link", { name: "下载可编辑流程图" })).toHaveAttribute("href", BASE + "/workflow/diagram");
  fireEvent.click(workflow.getByRole("button", { name: "创建分步会话" }));
  await workflow.findByText(/分步等待期间保持输出状态/);
  const select = (id: string) => workflow.getByRole("checkbox", { name: acquisitionLabel(id) });
  const run = workflow.getByRole("button", { name: "运行所选" });
  await waitFor(() => expect(select("A03")).toBeEnabled());
  fireEvent.click(select("A03"));
  fireEvent.click(run);
  expect(await screen.findByRole("alert")).toHaveTextContent("缺少前置模块：A02");
  expect(select("A01")).not.toBeChecked();

  fireEvent.click(select("A03"));
  for (const id of ["A01", "A02", "A03"]) fireEvent.click(select(id));
  expect(select("A04")).not.toBeChecked();
  fireEvent.click(run);
  const measurement = within(select("A03").closest("li")!);
  expect(await measurement.findByText("执行完成")).toBeVisible();
  expect(sentBodies(sessionUrl + "/steps", "POST")).toEqual([
    { revision: 0, step_ids: ["A03"] },
    { revision: 0, step_ids: ["A01", "A02", "A03"] },
  ]);
  const finish = workflow.getByRole("button", { name: "结束会话" });
  await waitFor(() => expect(finish).toBeEnabled());
  fireEvent.click(finish);
  expect(await workflow.findByText(/下方状态为已结束会话/)).toBeVisible();
  expect(sentBodies(sessionUrl + "/finish", "POST")).toEqual([{ revision: 1 }]);
}, 20_000);

it("预检失败不启动；历史只填回快照草稿并显示四张结果图", async () => {
  page();
  const preflight = await screen.findByRole("button", { name: "仅预检" });
  await waitFor(() => expect(preflight).toBeEnabled());
  fireEvent.click(preflight);
  expect(await screen.findByText("参数预检通过")).toBeVisible();
  preflightOk = false;
  fireEvent.click(screen.getByRole("button", { name: "预检并运行实验" }));
  expect(await screen.findByText("射频幅扫 预检未通过")).toBeVisible();
  expect(sentBodies(BASE + "/preflight", "POST")).toEqual([{ parameters }, { parameters }]);

  fireEvent.click(screen.getByRole("tab", { name: "历史" }));
  const detail = within(screen.getByRole("tabpanel", { name: "历史" }));
  expect(await detail.findByRole("button", { name: history.run_id })).toBeVisible();
  const fill = await detail.findByRole("button", { name: "填回参数" });
  expect(mockApi).toHaveBeenCalledWith(summaryUrl);
  for (const name of results.filter(item => item.endsWith(".png"))) {
    const image = detail.getByRole("img", { name });
    expect(image).toHaveAttribute("src", artifacts[name]);
  }
  const summary = "results/summary.json";
  const summaryLink = detail.getByRole("link", { name: summary });
  expect(summaryLink).toHaveAttribute("href", artifacts[summary]);
  expect(summaryLink).toHaveAttribute("download");
  fireEvent.click(fill);
  expect(screen.getByRole("tab", { name: "运行" })).toHaveAttribute("aria-selected", "true");
  expect(sentBodies(BASE + "/runs", "POST")).toEqual([]);
  expect(sentBodies(BASE + "/sessions", "POST")).toEqual([]);
}, 20_000);
