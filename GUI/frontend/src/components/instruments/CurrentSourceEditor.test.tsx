import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { api } from "../../api";
import type { GS200Snapshot } from "../../types/api";
import { CurrentSourceEditor } from "./CurrentSourceEditor";

vi.mock("../../api", () => ({ api: vi.fn() }));
const mockApi = vi.mocked(api);
const route = { mappingKey: "main_magnetic_field", deviceLibraryRevision: "d", physicalMappingRevision: "m" };
const sent = (index = 0) => JSON.parse(String(mockApi.mock.calls[index][1]?.body)).settings;

function open(patch: Partial<GS200Snapshot> = {}) {
  const snapshot = {
    type: "GS200", id: "gs200", label: "主磁场", resource: "", short_resource: "", options: {}, idn: "YOKOGAWA,GS210",
    source_function: "CURR", current_ma: 190, output: true, current_range_ma: 200, voltage_limit_v: 10, current_limit_ma: 200,
    min_current_ma: 0, max_current_ma: 200, ...patch,
  } as GS200Snapshot;
  const onSaved = vi.fn();
  render(<CurrentSourceEditor snapshot={snapshot} route={route} onSaved={onSaved} onError={vi.fn()} />);
  return onSaved;
}

beforeEach(() => { mockApi.mockReset(); mockApi.mockResolvedValue({} as never); });
afterEach(cleanup);

it("改电流先显示改动，应用时不带输出开关；关闭输出点一下就写入", async () => {
  const onSaved = open();
  fireEvent.change(screen.getByLabelText("电流设定值 (mA)"), { target: { value: "150" } });
  expect(screen.getByRole("status")).toHaveTextContent("未应用：电流 190 → 150 mA");
  fireEvent.click(screen.getByRole("button", { name: "应用并回读" }));
  await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
  expect(sent()).toEqual({ current_ma: 150 });
  fireEvent.click(screen.getByRole("button", { name: "关闭输出" }));
  await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(2));
  expect(sent(1)).toEqual({ output: false });
});

it("打开主磁场要确认并带上后端要求的确认标记", async () => {
  const onSaved = open({ output: false });
  fireEvent.click(screen.getByRole("button", { name: "打开输出" }));
  expect(screen.getByRole("group", { name: "确认打开输出" })).toHaveTextContent("将以 190 mA 打开输出");
  fireEvent.click(screen.getByRole("button", { name: "确认打开" }));
  await waitFor(() => expect(onSaved).toHaveBeenCalledOnce());
  expect(sent()).toEqual({ current_ma: 190, output: true, confirm_output_enable: true });
});

it("读不到电流设定值时不能打开，也不能应用", () => {
  open({ output: false, current_ma: null });
  expect(screen.getByRole("button", { name: "打开输出" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "应用并回读" })).toBeDisabled();
});
