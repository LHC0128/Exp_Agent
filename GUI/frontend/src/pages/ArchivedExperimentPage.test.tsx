import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api";
import { ExperimentPage } from "./ExperimentPage";

vi.mock("../api", () => ({ api: vi.fn() }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it.each([
  "mx-keithley-6221-main-field-calibration",
  "mx-keithley-6221-optimal-control-rf-sensitivity",
  "mx-keithley-6221-optimal-control-xyz-balance",
  "mx-keithley-6221-optimal-control-balanced-sensitivity",
  "mx-main-field-noise-spectrum", "mx-z-noise-spectrum", "noise-spectrum-xy-v2", "rf-sensitivity-aw-r",
  "aw-const-omega-awscale-check", "dg-am-comp-transfer-check", "rf-sensitivity-aw-frequency",
  "temperature-switch-pid-cycle", "aw-waveform-scope-check",
  "static-sensitivity-optimize", "static-sensitivity-optimize-local", "aw-const-omega-check",
  "xy-dc-voltage-calibration", "xy-aw-voltage-calibration",
])("旧书签 %s 只保留归档说明，不加载参数、会话、历史或接线", async id => {
  vi.mocked(api).mockImplementation(async path => {
    if (path === `/api/experiments/${id}`) return {
      id, title: "已归档实验", archived: true, archive_path: "old/experiments",
    } as never;
    if (path === "/api/jobs/old-job") return { id: "old-job", kind: `experiment:${id}`, status: "completed" } as never;
    throw new Error(`归档实验不应调用 ${path}`);
  });
  render(<MemoryRouter initialEntries={[`/experiments/${id}?job=old-job`]}><Routes>
    <Route path="/experiments/:experimentId" element={<ExperimentPage />} />
  </Routes></MemoryRouter>);
  expect(await screen.findByRole("heading", { name: "已归档实验" })).toBeVisible();
  expect(screen.getByText("old/experiments")).toBeVisible();
  expect(screen.getByRole("link", { name: "返回实验中心" })).toHaveAttribute("href", "/experiments");
  expect(screen.queryByRole("button", { name: /预检|运行|历史/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("tab")).not.toBeInTheDocument();
  expect(vi.mocked(api).mock.calls.map(([path]) => path).sort()).toEqual([`/api/experiments/${id}`, "/api/jobs/old-job"].sort());
  expect(vi.mocked(api).mock.calls.every(([, options]) => !options?.method)).toBe(true);
});
