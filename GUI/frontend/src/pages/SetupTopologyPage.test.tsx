import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { coil, COILS, MONITOR, NOW, QUANTITIES, REPORT } from "../components/topology/testData";
import { SetupTopologyPage } from "./SetupTopologyPage";

vi.mock("../components/topology/DriveReassignDialog", () => ({
  DriveReassignDialog: ({ quantity, onSaved, onClose }: { quantity: { label: string }; onSaved: () => void; onClose: () => void }) =>
    <div role="dialog" aria-label={`换端口：${quantity.label}`}><button type="button" onClick={() => { onSaved(); onClose(); }}>完成</button></div>,
}));

const IDLE = { ...MONITOR, job: null, devices: [], values: [], changes: [], phase: null, updated_at: null };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

async function open({ report = REPORT as unknown, monitor = IDLE as unknown, status = 200 } = {}) {
  const fetchMock = vi.fn(async (url: string) => String(url).startsWith("/api/setup-topology") ? json(report, status) : json(monitor));
  vi.stubGlobal("fetch", fetchMock);
  render(<MemoryRouter><SetupTopologyPage /></MemoryRouter>);
  if (status === 200) await screen.findByRole("group", { name: /装置剖面图/ });
  return () => fetchMock.mock.calls.filter(([url]) => url === "/api/setup-topology").length;
}
const row = (key: string) => document.querySelector<HTMLElement>(`.sd-row[data-key="${key}"]`)!;
const leaders = () => Array.from(document.querySelectorAll("[data-leader]"), item => item.getAttribute("data-leader"));
const detail = () => within(screen.getByRole("complementary", { name: "详情" }));

beforeEach(() => { vi.spyOn(Date, "now").mockReturnValue(NOW * 1000); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

describe("装置图", () => {
  it("接着的线圈有引线和电阻，没接的只画轮廓；没有记录时不写数值", async () => {
    await open();
    expect(leaders()).toEqual(["main:main", "x:cos-x", "y:cos-y", "z:z14"]);
    expect(screen.getByText("50 + 10 + 10 Ω")).toBeInTheDocument();
    expect(screen.getByText("串联电阻未登记")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "亥姆霍兹线圈 x，没接" })).toBeInTheDocument();
    expect(screen.getByText("示意，不按比例")).toBeInTheDocument();
    expect(await screen.findByText(/还没有运行记录/)).toBeInTheDocument();
    expect(document.querySelector(".sd-row .record")).toBeNull();
    expect(document.body.textContent).not.toMatch(/undefined|NaN/);
  });

  it("没有图上位置的物理量和线圈列在图下，缺映射的卡片写明", async () => {
    const keep = QUANTITIES.filter(item => item.key !== "Temp_Switch").map(item => item.key === "lockin_demod0" ? { ...item, key: "Spare", label: "备用解调" } : item);
    await open({ report: { ...REPORT, quantities: keep, coils: [...COILS, coil("grad", "gradient", "z", { label: "梯度线圈" })] } });
    const outside = within(screen.getByRole("group", { name: "不在图上" }));
    for (const text of ["时序信号2", "备用解调", "梯度线圈", "不认识的画法 gradient"]) expect(outside.getByText(text)).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "加热" })).toHaveTextContent("这套装置没有映射");
  });

  it("触发和时钟默认不显示，打开后写出来源", async () => {
    await open();
    expect(screen.queryByText("触发 ← 王湾z CH2")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("switch", { name: "显示触发和时钟" }));
    expect(within(row("Z_magnetic_field")).getByText("触发 ← 王湾z CH2")).toBeInTheDocument();
    expect(within(row("X_magnetic_field")).getByText("触发、时钟没有记录")).toBeInTheDocument();
    expect(screen.getByText("时序信号2（王湾z CH2）触发：Z方向磁场")).toBeInTheDocument();
  });

  it("读取失败显示原因", async () => {
    await open({ report: { detail: "设备映射解析失败" }, status: 500 });
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("装置拓扑读取失败：设备映射解析失败"));
  });
});

describe("详情", () => {
  it("点一路看完整链、标定值与接线；按 Esc 关闭", async () => {
    await open();
    fireEvent.click(row("Z_magnetic_field"));
    for (const text of ["阻尼电阻", "2.92 ± 0.03 Vpp", "现在不适用", "2026-11-18 · 回路换过", "610 Hz/mA", "接线一致", "没有记录。"]) expect(detail().getByText(text)).toBeInTheDocument();
    expect(detail().getByLabelText("Z方向磁场 接线通路")).toHaveTextContent("王湾z / CH1 Output → 阻尼电阻 / A → Z 方向线圈 / 端 1");
    fireEvent.keyDown(screen.getByRole("complementary", { name: "详情" }), { key: "Escape" });
    expect(screen.queryByRole("complementary", { name: "详情" })).not.toBeInTheDocument();
  });

  it("能换端口的才有按钮；保存后重新读取装置并关闭对话框", async () => {
    const reads = await open();
    fireEvent.click(row("lockin_demod0"));
    expect(detail().queryByRole("button", { name: "换端口" })).not.toBeInTheDocument();
    fireEvent.click(row("Y_magnetic_field"));
    fireEvent.click(detail().getByRole("button", { name: "换端口" }));
    expect(reads()).toBe(1);
    fireEvent.click(within(screen.getByRole("dialog", { name: "换端口：Y方向磁场" })).getByRole("button", { name: "完成" }));
    await waitFor(() => expect(reads()).toBe(2));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("没接的线圈可以用键盘打开，缺的资料写没登记", async () => {
    await open();
    fireEvent.keyDown(screen.getByRole("button", { name: "亥姆霍兹线圈 x，没接" }), { key: "Enter" });
    expect(detail().getByText("没接任何信号。")).toBeInTheDocument();
    expect(detail().getByText("2 组，每组 5 匝")).toBeInTheDocument();
    expect(detail().getAllByText("没登记")).toHaveLength(2);
  });

  it("从线圈跳到驱动它的那一路", async () => {
    await open();
    fireEvent.click(screen.getByRole("button", { name: "Cosine 线圈 X，接着" }));
    fireEvent.click(detail().getByRole("button", { name: "X方向磁场" }));
    expect(detail().getByText("X_magnetic_field")).toBeInTheDocument();
    expect(row("X_magnetic_field")).toHaveAttribute("aria-pressed", "true");
  });
});

describe("所选实验", () => {
  it("不能运行的排在前面；选中后不用的变淡，缺能力的写明改法", async () => {
    await open();
    const picker = screen.getByRole("combobox", { name: "看某个实验" });
    expect(Array.from(picker.querySelectorAll("optgroup"), group => group.label)).toEqual(["现在不能运行（1）", "能运行（1）"]);
    fireEvent.change(picker, { target: { value: "rf-sensitivity-aw" } });
    expect(row("Pump_laser_power")).toHaveClass("dim");
    expect(row("Z_magnetic_field")).not.toHaveClass("dim");
    expect(within(row("Y_magnetic_field")).getByText("✕ 缺 Burst、任意波")).toBeInTheDocument();
    const panel = within(screen.getByRole("region", { name: "所选实验" }));
    expect(panel.getByText("改法：把 Y方向磁场 改接到一台 DG 通道并更新映射")).toBeInTheDocument();
    expect(panel.getByRole("link", { name: "去实验页" })).toHaveAttribute("href", "/experiments/rf-sensitivity-aw");
  });
});

describe("监控记录", () => {
  it("数值标在对应的一路上，图下列出打开的输出、上报值与变更", async () => {
    await open({ monitor: MONITOR });
    expect(await within(row("Z_magnetic_field")).findByText("5 kHz 2.92 Vpp")).toBeInTheDocument();
    expect(screen.getByText(/正在运行 RF 灵敏度（DirectAW）/)).toBeInTheDocument();
    expect(screen.getByText("数值是程序的记录，不是仪器现在的读数")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "打开的输出" })).getAllByRole("listitem")).toHaveLength(2);
    expect(within(screen.getByRole("region", { name: "实验上报值" })).getByText("52.3")).toBeInTheDocument();
    expect(screen.getByText("Z方向磁场 · 输出 → 开")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "没有对应物理量的记录" })).getAllByRole("listitem")).toHaveLength(2);
  });

  it("重启后读回的记录写明是上次存盘", async () => {
    await open({ monitor: { ...MONITOR, restored: true, final: true, job: { ...MONITOR.job, status: "completed" } } });
    expect(await screen.findByText(/上次存盘的记录：RF 灵敏度（DirectAW） 已完成/)).toBeInTheDocument();
    expect(screen.getByText("最后记录为打开的输出")).toBeInTheDocument();
  });

  it("另一套装置的记录不标在图上", async () => {
    await open({ monitor: { ...MONITOR, job: { ...MONITOR.job, setup_id: "lhc" } } });
    expect(await screen.findByText("最近的运行记录来自另一套装置，没有标在图上")).toBeInTheDocument();
    expect(document.querySelector(".sd-row .record")).toBeNull();
  });
});
