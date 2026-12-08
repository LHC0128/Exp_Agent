// @ts-expect-error 前端类型配置不含 Node 内置模块；此导入仅用于 Vitest 读取仓库注册顺序文件。
import { readFileSync } from "node:fs";

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { api } from "../api";
import { ExperimentPage } from "./ExperimentPage";
import { experimentPageRoutes } from "./experimentPageRegistry";

// 记录挂载次数与挂载时收到的 experimentId：切换变体后若没有按 key 重挂载，
// 页面内部状态会沿用上一个变体，下面的断言会把这种残留直接暴露出来。
const rfPageMounts = vi.hoisted(() => [] as string[]);

vi.mock("./RFSensitivityDirectAWPage", async () => {
  const { createElement, useEffect, useState } = await import("react");
  return {
    RFSensitivityDirectAWPage: ({ experimentId }: { experimentId?: string }) => {
      const [mountedWith] = useState(() => String(experimentId));
      useEffect(() => { rfPageMounts.push(mountedWith); }, [mountedWith]);
      return createElement("div", { "data-testid": "rf-sensitivity-direct-aw" },
        `mounted=${mountedWith} current=${String(experimentId)}`);
    },
  };
});

vi.mock("../api", () => ({ api: vi.fn() }));

// 注册顺序文件是活动实验 ID 的唯一来源；前端路由必须完整覆盖它。
const frontendRoot = (globalThis as unknown as { process: { cwd(): string } }).process.cwd();
const registryOrder = readFileSync(
  frontendRoot + "/../../lab_workflows/experiments/registry_order.txt", "utf8",
) as string;
const STABLE_EXPERIMENT_IDS: readonly string[] = registryOrder
  .split(/\r?\n/)
  .map((id) => id.trim())
  .filter(Boolean);

function RouteSwitcher() {
  const navigate = useNavigate();
  return <>
    <button onClick={() => navigate("/experiments/rf-sensitivity-aw")}>切到 rf-sensitivity-aw</button>
    <button onClick={() => navigate("/experiments/rf-sensitivity-aw-known-noise")}>切到 rf-sensitivity-aw-known-noise</button>
  </>;
}

const show = (id: string) => render(
  <MemoryRouter initialEntries={[`/experiments/${id}`]}>
    <RouteSwitcher />
    <Routes>
      <Route path="/experiments/:experimentId" element={<ExperimentPage />} />
    </Routes>
  </MemoryRouter>,
);

beforeEach(() => { rfPageMounts.length = 0; });
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it("配置表恰好覆盖稳定实验 ID，不漏不多", () => {
  expect(Object.keys(experimentPageRoutes)).toHaveLength(STABLE_EXPERIMENT_IDS.length);
  expect([...Object.keys(experimentPageRoutes)].sort()).toEqual([...STABLE_EXPERIMENT_IDS].sort());
  for (const route of Object.values(experimentPageRoutes)) expect(route).toBeTypeOf("function");
});

it("双 ID 页面按 ID 传入 experimentId，并在切换变体时以 key 重挂载、不残留状态", async () => {
  show("rf-sensitivity-aw");
  const page = await screen.findByTestId("rf-sensitivity-direct-aw");
  expect(page).toHaveTextContent("mounted=rf-sensitivity-aw current=rf-sensitivity-aw");

  fireEvent.click(screen.getByRole("button", { name: "切到 rf-sensitivity-aw-known-noise" }));
  await waitFor(() => expect(screen.getByTestId("rf-sensitivity-direct-aw"))
    .toHaveTextContent("current=rf-sensitivity-aw-known-noise"));
  expect(screen.getByTestId("rf-sensitivity-direct-aw"))
    .toHaveTextContent("mounted=rf-sensitivity-aw-known-noise");
  expect(rfPageMounts).toEqual(["rf-sensitivity-aw", "rf-sensitivity-aw-known-noise"]);

  fireEvent.click(screen.getByRole("button", { name: "切到 rf-sensitivity-aw" }));
  await waitFor(() => expect(screen.getByTestId("rf-sensitivity-direct-aw"))
    .toHaveTextContent("current=rf-sensitivity-aw"));
  expect(rfPageMounts).toEqual(["rf-sensitivity-aw", "rf-sensitivity-aw-known-noise", "rf-sensitivity-aw"]);
});

it("未登记的 ID 回落 GenericExperimentPage", async () => {
  const id = "legacy-archived-experiment";
  expect(experimentPageRoutes[id]).toBeUndefined();
  vi.mocked(api).mockImplementation(async path => {
    if (path === `/api/experiments/${id}`) return {
      id, title: "已归档实验", archived: true, archive_path: "old/experiments",
    } as never;
    if (path === "/api/wiring") return {
      schema_version: 3, revision: "wiring-r1", objects: [], current: { links: [], settings: [] }, targets: {}, issues: [],
    } as never;
    if (path === "/api/device-ports") return { schema_version: 1, revision: "ports-r1", devices: [], presets: [] } as never;
    if (path === `/api/experiments/${id}/wiring-diff`) throw new Error("实验已归档，GUI 仅保留卡片");
    throw new Error(`未登记实验不应调用 ${path}`);
  });
  show(id);
  expect(await screen.findByRole("heading", { name: "已归档实验" })).toBeVisible();
  expect(screen.getByRole("link", { name: "返回实验中心" })).toHaveAttribute("href", "/experiments");
  expect(screen.queryByTestId("rf-sensitivity-direct-aw")).not.toBeInTheDocument();
});
