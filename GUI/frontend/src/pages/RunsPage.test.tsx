import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api";
import type { RunSummary, RunWiringResponse, RunsResponse } from "../types/api";
import { RunsPage } from "./RunsPage";

vi.mock("../api", () => ({ api: vi.fn() }));

const mockApi = vi.mocked(api);

const RUN: RunSummary = {
  id: "1001_120000_first",
  experiment_id: "demo-experiment",
  experiment_title: "示例实验",
  path: "data/Demo/1001_120000_first",
  artifacts: [],
  can_analyze: false,
  modified_at: 1,
};

const RUNS: RunsResponse = { total: 1, offset: 0, limit: 50, runs: [RUN] };

function plan(label: string) {
  return {
    links: [{
      a: { device: "信号源", port: "ch1 / CH1 Output" },
      b: { device: "接收器", port: "Signal Input / V" },
      kind: "cable" as const, label,
    }],
    settings: [{ device: "信号源", item: "参考时钟 / 10 MHz", value: "外部参考时钟" }],
  };
}

function wiring(overrides: Partial<RunWiringResponse> = {}): RunWiringResponse {
  return {
    available: true,
    recorded_revision: "abcdef1234567890abcdef",
    recorded_at: "1001_120000",
    objects: [],
    current: plan("当前线"),
    targets: { [RUN.experiment_id]: plan("目标线") },
    live_revision: "abcdef1234567890abcdef",
    matches_live: true,
    current_error: null,
    reason: null,
    note: "运行记录中的接线快照，不代表当时硬件实际状态或安全校验",
    ...overrides,
  } as RunWiringResponse;
}

function respond(body: RunWiringResponse) {
  mockApi.mockImplementation(async (url: string) => {
    if (url.startsWith("/api/runs?")) return RUNS as never;
    if (url === "/api/experiments") return [] as never;
    if (url === `/api/runs/${RUN.experiment_id}/${RUN.id}/wiring`) return body as never;
    throw new Error(`未预期的接口调用: ${url}`);
  });
}

async function expand() {
  render(<RunsPage />);
  fireEvent.click(await screen.findByRole("button", { name: "查看记录接线" }));
}

beforeEach(() => {
  mockApi.mockReset();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

describe("运行记录接线快照", () => {
  it("展开后显示修订、时间、连线与设置计数及固定说明", async () => {
    respond(wiring());
    await expand();
    expect(await screen.findByText("abcdef123456")).toBeInTheDocument();
    expect(screen.getByText(/记录时间：1001_120000/)).toBeInTheDocument();
    expect(screen.getByText("与当前接线清单一致")).toBeInTheDocument();
    expect(screen.getByText("当前接线：1 条连线 / 1 项设置")).toBeInTheDocument();
    expect(screen.getByText("目标接线（demo-experiment）：1 条连线 / 1 项设置")).toBeInTheDocument();
    expect(screen.getByText("当前接线连线（1）")).toBeInTheDocument();
    expect(screen.getByText("目标接线设置（1）")).toBeInTheDocument();
    expect(screen.getByText("信号源 / ch1 / CH1 Output ↔ 接收器 / Signal Input / V · 目标线")).toBeInTheDocument();
    // 当前接线与目标接线各有一条同样的设置项。
    expect(screen.getAllByText("信号源 / 参考时钟 / 10 MHz = 外部参考时钟")).toHaveLength(2);
    expect(screen.getAllByText(/记录快照不代表当时硬件实际状态或安全校验/).length).toBeGreaterThan(0);
  });

  it("当前接线清单变化时显示已变更", async () => {
    respond(wiring({ matches_live: false, live_revision: "ffffffffffffffff" }));
    await expand();
    expect(await screen.findByText("当前接线清单已变更")).toBeInTheDocument();
  });

  it("旧运行记录旧版接线图时按 reason 如实说明且不请求写接口", async () => {
    respond(wiring({
      available: false, current: null, targets: null, objects: null, matches_live: null, recorded_revision: null,
      reason: "该运行记录的是旧版接线图（schema_version 1），新版不再解析",
    }));
    await expand();
    expect(await screen.findByText("该运行记录的是旧版接线图（schema_version 1），新版不再解析")).toBeInTheDocument();
    expect(screen.queryByText("当前接线：1 条连线 / 1 项设置")).not.toBeInTheDocument();
    for (const [, options] of mockApi.mock.calls) {
      const method = (options as RequestInit | undefined)?.method;
      expect(method === undefined || method === "GET").toBe(true);
    }
  });

  it("当前接线清单不可读时保留记录快照并提示", async () => {
    respond(wiring({
      live_revision: null, matches_live: null, current_error: "接线清单损坏或结构非法：bad",
    }));
    await expand();
    expect(await screen.findByText("当前接线清单不可读")).toBeInTheDocument();
    expect(screen.getByText(/无法读取当前接线清单，以下仅为运行记录快照/)).toBeInTheDocument();
    expect(screen.getByText("目标接线（demo-experiment）：1 条连线 / 1 项设置")).toBeInTheDocument();
  });

  it("收起或卸载时中止未完成请求", async () => {
    let signal: AbortSignal | undefined;
    mockApi.mockImplementation((url: string, options?: RequestInit) => {
      if (url.startsWith("/api/runs?")) return Promise.resolve(RUNS as never);
      if (url === "/api/experiments") return Promise.resolve([] as never);
      if (url.endsWith("/wiring")) {
        signal = options?.signal ?? undefined;
        return new Promise(() => {});
      }
      return Promise.reject(new Error(`未预期的接口调用: ${url}`));
    });
    const view = render(<RunsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "查看记录接线" }));
    await waitFor(() => expect(signal).toBeDefined());
    view.unmount();
    expect(signal?.aborted).toBe(true);
  });
});
