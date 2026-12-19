import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { coil, COILS, MONITOR, NOW, QUANTITIES, REPORT } from "../components/topology/testData";
import { SetupProvider } from "../components/setups/SetupContext";
import { SetupTopologyPage } from "./SetupTopologyPage";

vi.mock("../components/topology/DriveReassignDialog", () => ({
  DriveReassignDialog: ({ quantity, onSaved, onClose }: { quantity: { label: string }; onSaved: () => void; onClose: () => void }) =>
    <div role="dialog" aria-label={`换端口：${quantity.label}`}><button type="button" onClick={() => { onSaved(); onClose(); }}>完成</button></div>,
}));

const CHANNEL = {
  number: 1, label: "Z", mapping_key: "Z_magnetic_field", mapping_keys: ["Z_magnetic_field"], read_only: false, output: false, shape: "SINusoid", frequency: 5000, amplitude: 2.9,
  offset: 0, phase: 0, voltage_unit: "VPP", load: 50, square_duty: null, ramp_symmetry: null, pulse_width: null, pulse_delay: null, mod: { enabled: false }, burst: { enabled: false }, readback_errors: [],
};
const target = (mapping_key: string, kind: string) => ({ mapping_key, kind, label: mapping_key, description: "", device_id: "dg", device_label: "", model: "DG4000", short_resource: "",
  endpoint: null, shared_mapping_keys: [], safety: { min: -5, max: 5 }, read_only: false });
const TARGETS = [target("Z_magnetic_field", "generator"), target("X_magnetic_field", "generator"), target("lockin_demod0", "hf2")];
const generator = (patch: object = {}) => ({ type: "DG4000", id: "dg", label: "", resource: "", short_resource: "", options: {}, idn: "", reference_clock: "EXT", channels: [{ ...CHANNEL, ...patch }] });

const IDLE = { ...MONITOR, job: null, devices: [], values: [], changes: [], phase: null, updated_at: null };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

/** 控制接口的假回复：默认按写入内容更新一路信号源再读回。 */
let channel: object;
let monitorReply: unknown;
let refuse: { body: unknown; status: number } | undefined;
/** 物理量映射的修订号；请求带的不是它就按修订过期拒绝。 */
let mapping = "m";
/** 装置登记里改过的光路。 */
let beam: string | undefined;
/** 让写入请求等到测试放行，再按给定内容失败或照常成功。 */
let held: { promise: Promise<void>; fail?: string } | undefined;
function holdWrite(fail?: string) {
  let release = () => {};
  held = { promise: new Promise(resolve => { release = resolve; }), fail };
  return () => release();
}
const calls: { method: string; url: string; body?: { settings?: unknown } }[] = [];

async function open({ report = REPORT as unknown, monitor = IDLE as unknown, status = 200, path = "/topology" } = {}) {
  monitorReply = monitor;
  vi.stubGlobal("fetch", vi.fn(async (input: string, options: RequestInit = {}) => {
    const url = String(input), method = options.method ?? "GET", body = options.body ? JSON.parse(String(options.body)) : undefined;
    calls.push({ method, url, body });
    if (url === "/api/setup-topology") return json({ ...report as object, ...beam && { beam_geometry: beam } }, status);
    if (url.startsWith("/api/setups")) {
      if (method === "PATCH") beam = body.beam_geometry;
      return json({ revision: `s-${beam}`, active: "default", stored: true, setups: [{ id: "default", label: "王湾装置", archived: false, beam_geometry: beam ?? "mx" }] });
    }
    if (url === "/api/control-targets") return json({ device_library_revision: "d", physical_mapping_revision: mapping, targets: TARGETS });
    if (url.startsWith("/api/control-targets/")) {
      const write = method === "PUT" ? held : undefined;
      await write?.promise;
      if (write?.fail) return json({ detail: write.fail }, 502);
      if (refuse) return json(refuse.body, refuse.status);
      if (body.physical_mapping_revision !== mapping) {
        return new Response(JSON.stringify({ detail: "映射已变化" }), { status: 409, headers: { "content-type": "application/json", "X-Error-Code": "revision_conflict" } });
      }
      if (method === "PUT") channel = { ...channel, ...body.settings };
      const read_at = new Date(NOW * 1000).toISOString();
      if (url.endsWith("refresh-all")) {
        return json({ results: [{ target: TARGETS[0], snapshot: generator(channel), read_at, error: null }, { target: TARGETS[1], snapshot: null, read_at: null, error: "连接超时" }] });
      }
      return json({ target: TARGETS.find(item => url.includes(item.mapping_key)), snapshot: generator(channel), read_at });
    }
    return json(monitorReply);
  }));
  render(<MemoryRouter initialEntries={[path]}><SetupProvider><SetupTopologyPage /></SetupProvider></MemoryRouter>);
  if (status === 200) await screen.findByRole("group", { name: /装置剖面图/ });
}
const count = (url: string, method = "GET") => calls.filter(item => item.url === url && item.method === method).length;
const settings = () => calls.filter(item => item.method === "PUT").map(item => item.body?.settings);
const REFRESH_Z = "/api/control-targets/Z_magnetic_field/refresh";
const row = (key: string) => document.querySelector<HTMLElement>(`.sd-row[data-key="${key}"]`)!;
const leaders = () => Array.from(document.querySelectorAll("[data-leader]"), item => item.getAttribute("data-leader"));
const detail = () => within(screen.getByRole("complementary", { name: "详情" }));

beforeEach(() => { vi.spyOn(Date, "now").mockReturnValue(NOW * 1000); channel = {}; refuse = undefined; held = undefined; beam = undefined; mapping = "m"; calls.length = 0; });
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
    for (const text of ["阻尼电阻", "2.92 ± 0.03 Vpp", "现在不适用", "2026-11-18 · 回路换过", "610 Hz/mA", "接线一致"]) expect(detail().getByText(text)).toBeInTheDocument();
    for (const title of ["接线与换端口", "线圈、触发等资料"]) expect(detail().getByText(title).closest("details")).not.toHaveAttribute("open");
    expect(detail().getByText("王湾z CH1 → Z 向小线圈（14 匝）")).toBeInTheDocument();
    expect(detail().getByLabelText("Z方向磁场 接线通路")).toHaveTextContent("王湾z / CH1 Output → 阻尼电阻 / A → Z 方向线圈 / 端 1");
    fireEvent.keyDown(screen.getByRole("complementary", { name: "详情" }), { key: "Escape" });
    expect(screen.queryByRole("complementary", { name: "详情" })).not.toBeInTheDocument();
  });

  it("能换端口的才有按钮；保存后重新读取装置并关闭对话框", async () => {
    await open();
    fireEvent.click(row("lockin_demod0"));
    expect(detail().queryByRole("button", { name: "换端口" })).not.toBeInTheDocument();
    fireEvent.click(row("Y_magnetic_field"));
    fireEvent.click(detail().getByRole("button", { name: "换端口" }));
    expect(count("/api/setup-topology")).toBe(1);
    fireEvent.click(within(screen.getByRole("dialog", { name: "换端口：Y方向磁场" })).getByRole("button", { name: "完成" }));
    await waitFor(() => expect([count("/api/setup-topology"), count("/api/control-targets")]).toEqual([2, 2]));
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
    expect(Array.from(picker.querySelectorAll("optgroup"), group => group.label)).toEqual(["现在不能运行（1）", "要先改光路（1）", "能运行（1）"]);
    fireEvent.change(picker, { target: { value: "rf-sensitivity-aw" } });
    expect(row("Pump_laser_power")).toHaveClass("dim");
    expect(row("Z_magnetic_field")).not.toHaveClass("dim");
    expect(within(row("Y_magnetic_field")).getByText("✕ 缺 Burst、任意波")).toBeInTheDocument();
    const panel = within(screen.getByRole("region", { name: "所选实验" }));
    expect(panel.getByText("改法：把 Y方向磁场 改接到一台 DG 通道并更新映射")).toBeInTheDocument();
    expect(panel.getByRole("link", { name: "去实验页" })).toHaveAttribute("href", "/experiments/rf-sensitivity-aw");
  });
});

describe("光路", () => {
  const drawn = () => document.querySelector("[data-beam]")?.getAttribute("data-beam");
  const needed = () => document.querySelector("[data-needed]")?.getAttribute("data-needed");

  it("Mx 光路画出 AOM 与 RF 开关，点器件打开对应的一路", async () => {
    await open();
    expect(drawn()).toBe("mx");
    fireEvent.click(screen.getByText("AOM"));
    expect(detail().getByRole("heading", { name: "Pump调制" })).toBeInTheDocument();
    expect(needed()).toBeUndefined();
  });

  it("所选实验要另一种光路时提醒，并标出 Pump 要改到哪里", async () => {
    await open();
    fireEvent.change(screen.getByRole("combobox", { name: "看某个实验" }), { target: { value: "t2-calibration" } });
    expect(screen.getByText("光路不对，要 Bell-Bloom 光路")).toBeInTheDocument();
    expect(screen.queryByText("✓ 能运行")).toBeNull();
    expect([drawn(), needed()]).toEqual(["mx", "bell-bloom"]);
  });

  it("在 Pump 详情里改登记，装置图跟着换", async () => {
    await open();
    fireEvent.change(screen.getByRole("combobox", { name: "看某个实验" }), { target: { value: "t2-calibration" } });
    fireEvent.click(screen.getByRole("button", { name: "Mx 光路" }));
    const button = detail().getByRole("button", { name: "登记为 Bell-Bloom 光路" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    await waitFor(() => expect(drawn()).toBe("bell-bloom"));
    expect(calls.find(item => item.method === "PATCH")).toMatchObject({ url: "/api/setups/default", body: { beam_geometry: "bell-bloom", base_revision: "s-undefined" } });
    expect(needed()).toBeUndefined();
    expect(screen.getByText("✓ 能运行")).toBeInTheDocument();
  });

  it("实验运行时不能改登记", async () => {
    await open({ monitor: MONITOR });
    fireEvent.click(screen.getByRole("button", { name: "Mx 光路" }));
    await screen.findAllByText(/正在运行/);
    expect(detail().getByRole("button", { name: "登记为 Bell-Bloom 光路" })).toBeDisabled();
  });

  it("没登记光路时写明，选实验也不判断对不对", async () => {
    await open({ report: { ...REPORT, beam_geometry: null } });
    expect(drawn()).toBe("unknown");
    expect(screen.getByRole("button", { name: "光路没登记" })).toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "看某个实验" }), { target: { value: "t2-calibration" } });
    expect(needed()).toBeUndefined();
  });
});

describe("控制", () => {
  it("点一路自动读一次仪器；改动先列出，应用后才写入并更新图", async () => {
    await open();
    expect(count(REFRESH_Z, "POST")).toBe(0);
    fireEvent.click(row("Z_magnetic_field"));
    fireEvent.change(await detail().findByLabelText("频率"), { target: { value: "6000" } });
    expect(count(REFRESH_Z, "POST")).toBe(1);
    expect(detail().getByRole("status")).toHaveTextContent("未应用：频率 5 → 6 kHz");
    expect(settings()).toEqual([]);
    fireEvent.click(detail().getByRole("button", { name: "应用并回读" }));
    expect(await within(row("Z_magnetic_field")).findByText("6 kHz 2.9 Vpp")).toBeInTheDocument();
    expect(settings()).toEqual([expect.objectContaining({ frequency: 6000, amplitude: 2.9 })]);
    expect(count(REFRESH_Z, "POST")).toBe(1);
  });

  it("打开输出要确认，关闭点一下就写；图头的路数跟着变", async () => {
    await open();
    fireEvent.click(row("Z_magnetic_field"));
    fireEvent.click(await detail().findByRole("button", { name: "打开输出" }));
    expect(detail().getByRole("group", { name: "确认打开输出" })).toHaveTextContent("将以 正弦 · 5 kHz · 2.9 Vpp 打开输出");
    expect(settings()).toEqual([]);
    expect(screen.getByText("○ 已知的都关着")).toBeInTheDocument();
    expect(screen.getByText("另有 1 路没有记录")).toHaveAttribute("title", "X方向磁场");
    fireEvent.click(detail().getByRole("button", { name: "确认打开" }));
    expect(await screen.findByText("● 1 路开着")).toHaveAttribute("title", "Z方向磁场");
    fireEvent.click(detail().getByRole("button", { name: "关闭输出" }));
    expect(await screen.findByText("○ 已知的都关着")).toBeInTheDocument();
    expect(settings()[1]).toEqual({ output: false });
  });

  it("实验运行时只显示程序记录、不读仪器；跑完自动读", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    try {
      await open({ monitor: MONITOR });
      fireEvent.click(row("Z_magnetic_field"));
      expect(await detail().findByText("正在运行「RF 灵敏度（DirectAW）」，这期间只能看，不能改。")).toBeInTheDocument();
      expect(detail().getByText("（读回 2.9199）")).toBeInTheDocument();
      expect(detail().queryByRole("button", { name: "应用并回读" })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "读取全部" })).toBeDisabled();
      expect(count(REFRESH_Z, "POST")).toBe(0);
      monitorReply = { ...MONITOR, final: true, job: { ...MONITOR.job, status: "completed" } };
      vi.advanceTimersByTime(1600);
      expect(await detail().findByRole("button", { name: "应用并回读" })).toBeInTheDocument();
      expect(count(REFRESH_Z, "POST")).toBe(1);
    } finally { vi.useRealTimers(); }
  });

  it("读不到时说明原因并退回程序记录，不自动反复重试", async () => {
    refuse = { body: { detail: "其他硬件任务正在运行" }, status: 409 };
    await open();
    fireEvent.click(row("Z_magnetic_field"));
    expect(await detail().findByRole("alert")).toHaveTextContent("其他硬件任务正在运行");
    expect(detail().getByText("没有程序记录。")).toBeInTheDocument();
    expect(count(REFRESH_Z, "POST")).toBe(1);
    refuse = undefined;
    fireEvent.click(detail().getByRole("button", { name: "重新读取" }));
    expect(await detail().findByLabelText("频率")).toBeInTheDocument();
    expect(detail().queryByRole("alert")).not.toBeInTheDocument();
  });

  it("写入失败后重读这一路，错误留在面板上", async () => {
    await open();
    channel = { output: true };
    fireEvent.click(row("Z_magnetic_field"));
    const frequency = await detail().findByLabelText("频率");
    fireEvent.change(frequency, { target: { value: "6000" } });
    const answer = vi.mocked(fetch);
    const normal = answer.getMockImplementation()!;
    answer.mockImplementation(async (url, options: RequestInit = {}) => {
      if (options.method !== "PUT") return normal(url, options);
      channel = { output: false };  // 后端写入失败后已把输出关掉
      return json({ detail: "仪器操作失败: 回读不符" }, 502);
    });
    fireEvent.click(detail().getByRole("button", { name: "应用并回读" }));
    expect(await detail().findByText("输出关着")).toBeInTheDocument();
    expect(detail().getByRole("alert")).toHaveTextContent("没写成功。仪器操作失败: 回读不符");
    expect(count(REFRESH_Z, "POST")).toBe(2);
  });

  it("读取全部把读到的标在图上，没读到的写明几路", async () => {
    await open();
    fireEvent.click(screen.getByRole("button", { name: "读取全部" }));
    expect(await within(row("Z_magnetic_field")).findByText("5 kHz 2.9 Vpp")).toBeInTheDocument();
    expect(screen.getByText("✕ 1 路没读到")).toHaveAttribute("title", "X方向磁场：连接超时");
  });

  it("没有控制目标的一路不读仪器", async () => {
    await open();
    fireEvent.click(row("Pump_laser_power"));
    expect(detail().getByText("这一路不能在界面上控制。")).toBeInTheDocument();
    expect(calls.filter(item => item.method === "POST")).toEqual([]);
  });
});

describe("从旧的设备控制页地址跳来", () => {
  it("直接选中地址里的那一路并读一次；设置项多的一路详情加宽", async () => {
    await open({ path: "/topology?target=lockin_demod0" });
    expect(detail().getByRole("heading", { level: 2 })).toHaveTextContent("锁相解调器 0");
    await waitFor(() => expect(count("/api/control-targets/lockin_demod0/refresh", "POST")).toBe(1));
    const stage = screen.getByRole("complementary", { name: "详情" }).parentElement!;
    expect(stage).toHaveClass("with-detail", "roomy");
    fireEvent.click(row("Z_magnetic_field"));
    expect(stage).not.toHaveClass("roomy");
  });

  it("地址里的名字这套装置没有时照常打开，不留空栏", async () => {
    await open({ path: "/topology?target=nope" });
    expect(screen.queryByRole("complementary", { name: "详情" })).not.toBeInTheDocument();
    expect(document.querySelector(".sd-stage")).not.toHaveClass("with-detail");
  });
});

describe("读写互相影响时", () => {
  /** 选中 Z、等读到、把频率改成 6 kHz 并点应用；写入停在半路。 */
  async function applyZ() {
    fireEvent.click(row("Z_magnetic_field"));
    fireEvent.change(await detail().findByLabelText("频率"), { target: { value: "6000" } });
    fireEvent.click(detail().getByRole("button", { name: "应用并回读" }));
  }

  it("写入失败又重读不到时，写入失败的原因仍然留着", async () => {
    const release = holdWrite("[安全收尾失败] 输出可能仍开启");
    await open();
    await applyZ();
    refuse = { body: { detail: "连接超时" }, status: 502 };
    release();
    expect(await detail().findByText("连接超时")).toBeInTheDocument();
    expect(detail().getByText("没写成功。[安全收尾失败] 输出可能仍开启")).toBeInTheDocument();
  });

  it("写入途中切到另一路：先等写完再读；失败写在图头并注明是哪一路，点掉才消失", async () => {
    const release = holdWrite("输出可能仍开启");
    await open();
    await applyZ();
    fireEvent.click(row("X_magnetic_field"));
    expect(screen.getByRole("button", { name: "读取全部" })).toBeDisabled();
    expect(count("/api/control-targets/X_magnetic_field/refresh", "POST")).toBe(0);
    release();
    const notice = await screen.findByText("Z方向磁场：没写成功。输出可能仍开启");
    expect(await detail().findByLabelText("频率")).toBeInTheDocument();
    expect(count("/api/control-targets/X_magnetic_field/refresh", "POST")).toBe(1);
    expect(notice).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "知道了" }));
    expect(screen.queryByText(/没写成功/)).not.toBeInTheDocument();
  });

  it("写入失败但仪器没变时，没应用的数值还在，打开确认已收起", async () => {
    const release = holdWrite("超出安全范围");
    await open();
    fireEvent.click(row("Z_magnetic_field"));
    fireEvent.change(await detail().findByLabelText("幅度"), { target: { value: "0.2" } });
    fireEvent.click(detail().getByRole("button", { name: "打开输出" }));
    fireEvent.click(detail().getByRole("button", { name: "确认打开" }));
    release();
    expect(await detail().findByText("没写成功。超出安全范围")).toBeInTheDocument();
    await waitFor(() => expect(count(REFRESH_Z, "POST")).toBe(2));
    expect(detail().getByLabelText("幅度")).toHaveValue(0.2);
    expect(detail().queryByRole("button", { name: "确认打开" })).not.toBeInTheDocument();
  });

  it("映射在别处改过：重新载入后旧读数作废，按新端口重读，装置图一起重取", async () => {
    await open();
    channel = { amplitude: 1.1 };
    fireEvent.click(row("Z_magnetic_field"));
    expect(await detail().findByLabelText("幅度")).toHaveValue(1.1);
    mapping = "m2"; channel = { amplitude: 0.3 };
    fireEvent.click(screen.getByRole("button", { name: "重新载入配置" }));
    await waitFor(() => expect(detail().getByLabelText("幅度")).toHaveValue(0.3));
    expect(calls.filter(item => item.url === REFRESH_Z).at(-1)?.body).toMatchObject({ physical_mapping_revision: "m2" });
    expect(detail().queryByRole("alert")).not.toBeInTheDocument();
    expect(count("/api/setup-topology")).toBeGreaterThan(1);
  });

  it("写入时才发现映射变了：不写入，说明原因并自动按新端口重读", async () => {
    await open();
    fireEvent.click(row("Z_magnetic_field"));
    fireEvent.change(await detail().findByLabelText("频率"), { target: { value: "6000" } });
    mapping = "m2"; channel = { frequency: 700 };
    fireEvent.click(detail().getByRole("button", { name: "应用并回读" }));
    await waitFor(() => expect(detail().getByLabelText("频率")).toHaveValue(700));
    expect(detail().getByText("没写成功。映射已变化")).toBeInTheDocument();
    await waitFor(() => expect(count("/api/setup-topology")).toBe(2));
    expect(count(REFRESH_Z, "POST")).toBe(2);
  });

  it("换端口后自动按新端口读，不报修订过期", async () => {
    await open();
    fireEvent.click(row("Z_magnetic_field"));
    await detail().findByLabelText("频率");
    fireEvent.click(detail().getByRole("button", { name: "换端口" }));
    mapping = "m2"; channel = { frequency: 700 };
    fireEvent.click(screen.getByRole("button", { name: "完成" }));
    await waitFor(() => expect(detail().getByLabelText("频率")).toHaveValue(700));
    expect(screen.queryByText(/映射已变化/)).not.toBeInTheDocument();
    expect(count(REFRESH_Z, "POST")).toBe(2);
  });

  it("两次轮询之间就跑完的实验也让旧读数作废并重读", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    try {
      const done = { ...MONITOR, final: true, devices: [], job: { ...MONITOR.job, id: "a", status: "completed" } };
      await open({ monitor: done });
      channel = { output: true };
      fireEvent.click(row("Z_magnetic_field"));
      expect(await detail().findByText("输出开着")).toBeInTheDocument();
      channel = { output: false };
      monitorReply = { ...done, job: { ...done.job, id: "b" } };
      vi.advanceTimersByTime(1600);
      expect(await detail().findByText("输出关着")).toBeInTheDocument();
      expect(count(REFRESH_Z, "POST")).toBe(2);
    } finally { vi.useRealTimers(); }
  });
});

describe("页面上只留需要的", () => {
  it("「更多」点里面不收起，点外面收起", async () => {
    await open();
    const more = screen.getByText("更多").closest("details")!;
    more.open = true;
    fireEvent.pointerDown(within(more).getByText("显示触发和时钟"));
    expect(more.open).toBe(true);
    fireEvent.pointerDown(document.body);
    expect(more.open).toBe(false);
  });


  it("没有上报值、变更记录和明细表；次要入口收在「更多」里", async () => {
    await open({ monitor: MONITOR });
    expect(await within(row("Z_magnetic_field")).findByText("5 kHz 2.92 Vpp")).toBeInTheDocument();
    for (const text of ["实验上报值", "设置变更记录", /明细表/, /记录为打开的输出/]) expect(screen.queryByText(text)).not.toBeInTheDocument();
    const more = screen.getByText("更多").closest("details")!;
    expect(more).not.toHaveAttribute("open");
    const config = within(within(more).getByRole("navigation", { name: "设备配置", hidden: true }));
    expect(config.getAllByRole("link", { hidden: true }).map(item => [item.textContent, item.getAttribute("href")])).toEqual([
      ["设备库", "/instruments?view=library"], ["物理量映射", "/instruments?view=mapping"], ["装置", "/instruments?view=setups"], ["设备端口建档", "/instruments/ports"]]);
    expect(within(more).getByRole("switch", { name: "显示触发和时钟", hidden: true })).toBeInTheDocument();
  });
});

describe("程序记录", () => {
  it("运行中写明实验名与阶段，图头写几路开着", async () => {
    await open({ monitor: MONITOR });
    expect(await screen.findByText(/正在运行 RF 灵敏度（DirectAW） · 阶段 scan/)).toBeInTheDocument();
    expect(screen.getByText("● 2 路开着")).toHaveAttribute("title", "Z方向磁场、Y方向磁场");
  });

  it("开着但不在图上的输出另外写出来", async () => {
    const [dg, lockin] = MONITOR.devices;
    const stray = { ...dg.entries[3], set: { ...dg.entries[3].set!, value: true, phase: "run" } };
    await open({ monitor: { ...MONITOR, devices: [{ ...dg, entries: [stray] }, lockin] } });
    expect(await screen.findByText("● 另有 1 路不在图上：王湾z CH2")).toBeInTheDocument();
  });

  it("重启后读回的记录写明是上次存盘", async () => {
    await open({ monitor: { ...MONITOR, restored: true, final: true, job: { ...MONITOR.job, status: "completed" } } });
    expect(await screen.findByText(/上次存盘的记录：RF 灵敏度（DirectAW） 已完成/)).toBeInTheDocument();
  });

  it("另一套装置的记录不标在图上", async () => {
    await open({ monitor: { ...MONITOR, job: { ...MONITOR.job, setup_id: "lhc", status: "completed" } } });
    expect(await screen.findByText("最近的运行记录来自另一套装置，没有标在图上")).toBeInTheDocument();
    expect(document.querySelector(".sd-row .record")).toBeNull();
  });
});
