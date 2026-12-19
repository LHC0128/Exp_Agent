import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DriveReassignDialog, type DriveChange, type DriveChangePreview, type DriveOptions, type DriveReassignDialogProps } from "./DriveReassignDialog";

const quantity = { key: "Y_magnetic_field", label: "Y方向磁场" } as DriveReassignDialogProps["quantity"];
const BASE = "/api/setup-topology/drives/Y_magnetic_field";

const options: DriveOptions = {
  key: "Y_magnetic_field", label: "Y方向磁场",
  current: { device_id: "mfli", short_text: "MFLI 锁相放大器 输出 1", endpoint: { kind: "signal_output", index: 0 }, coils: ["cos-y"], loop: "y-mfli" },
  ports: [
    { device_id: "dg_z", device_label: "王湾z", short_text: "王湾z CH2", endpoint: { kind: "channel", index: 2 }, capabilities: ["sine"], occupied_by: [{ key: "Time_sequence_2", label: "时序信号2" }], current: false },
    { device_id: "dg_xy", device_label: "王湾xy", short_text: "王湾xy CH2", endpoint: { kind: "channel", index: 2 }, capabilities: ["sine", "infinite_burst"], occupied_by: [], current: false },
    { device_id: "hf2", device_label: "HF2 锁相放大器", short_text: "HF2 锁相放大器 输出 2", endpoint: { kind: "signal_output", index: 1 }, capabilities: [], occupied_by: [], current: false },
    { device_id: "mfli", device_label: "MFLI 锁相放大器", short_text: "MFLI 锁相放大器 输出 1", endpoint: { kind: "signal_output", index: 0 }, capabilities: ["dc", "sine"], occupied_by: [], current: true },
  ],
  coils: [{ id: "hh-y", label: "亥姆霍兹线圈 y", current: false }, { id: "cos-y", label: "Cosine 线圈 Y", current: true }],
  loops: [
    { id: "y-mfli", label: "Y 通道 MFLI 驱动", series: [{ name: "串联电阻", ohm: null }], series_ohm: null, current: true },
    { id: "z-dg", label: "Z 通道 DG 直驱", series: [{ name: "阻尼电阻", ohm: 10 }], series_ohm: 10, current: false },
    { id: "bare", label: "直连", series: [], series_ohm: 0, current: false },
  ],
  capability_labels: { sine: "普通正弦", infinite_burst: "无限 Burst", dc: "直流" },
  wiring_mismatch: null, setup_id: "default", mapping_revision: "m1", wiring_revision: "w1", coils_revision: "c1",
};

const preview: DriveChangePreview = {
  errors: [], warnings: ["映射说明文字不会自动改"], changes: ["驱动端口：MFLI 锁相放大器 输出 1 → 王湾xy CH2"],
  unplug: ["MFLI 锁相放大器 / V ↔ Y 小场线圈 / 驱动输入"], plug: ["王湾xy / CH2 Output ↔ Y 小场线圈 / 驱动输入"],
  experiments_gain: [{ id: "y-burst", title: "Y 外触发实验" }], experiments_lose: [{ id: "y-dc", title: "Y 直流实验" }],
};

type Call = { method: string; path: string; body?: DriveChange };
type Reply = { status?: number; body: unknown; code?: string };
let calls: Call[];
/** 按「方法 路径后缀」给回应；可在用例里替换。 */
let replies: Record<string, (body?: DriveChange) => Reply | Promise<Reply>>;

beforeEach(() => {
  calls = [];
  replies = {
    "GET /options": () => ({ body: options }),
    "POST /preview": () => ({ body: preview }),
    "PUT ": () => ({ body: preview }),
  };
  vi.stubGlobal("fetch", vi.fn(async (path: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    const body = init.body ? JSON.parse(String(init.body)) as DriveChange : undefined;
    calls.push({ method, path, body });
    const reply = await replies[`${method} ${path.slice(BASE.length)}`](body);
    return new Response(JSON.stringify(reply.body), {
      status: reply.status ?? 200, headers: { "content-type": "application/json", ...(reply.code ? { "X-Error-Code": reply.code } : {}) },
    });
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

function open() {
  const onClose = vi.fn();
  const onSaved = vi.fn();
  const view = render(<DriveReassignDialog quantity={quantity} onClose={onClose} onSaved={onSaved} />);
  return { onClose, onSaved, ...view };
}
const port = () => screen.findByLabelText<HTMLSelectElement>(/^驱动端口/);
const choose = (element: HTMLElement, value: string) => fireEvent.change(element, { target: { value } });
const saveButton = () => screen.getByRole<HTMLButtonElement>("button", { name: "保存记录" });
const sent = (method: string) => calls.filter(call => call.method === method);

describe("DriveReassignDialog", () => {
  it("列出各设备端口，占用的端口不可选并写出占用者", async () => {
    open();
    const select = await port();
    expect(screen.getByRole("dialog", { name: "换端口：Y方向磁场" })).toHaveAttribute("aria-modal", "true");
    expect(select.value).toBe("mfli|signal_output|0");
    expect([...select.querySelectorAll("optgroup")].map(item => item.label)).toEqual(["王湾z", "王湾xy", "HF2 锁相放大器", "MFLI 锁相放大器"]);
    expect(within(select).getByRole("option", { name: "王湾z CH2（已被 时序信号2 占用）" })).toBeDisabled();
    expect(within(select).getByRole("option", { name: "MFLI 锁相放大器 输出 1（当前）" })).toBeEnabled();
    expect(screen.getByText("可输出：直流、普通正弦")).toBeInTheDocument();
    expect(within(screen.getByLabelText("回路")).getAllByRole("option").map(item => item.textContent)).toEqual([
      "不标回路", "Y 通道 MFLI 驱动（串联阻值未知）（当前）", "Z 通道 DG 直驱（串联 10 Ω）", "直连（无串联元件）", "登记新回路…"]);
    expect(screen.getByText(/保存后请按清单实际拔插线/)).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
    choose(select, "hf2|signal_output|1");
    expect(screen.getByText(/驱动层不支持用该端口/)).toBeInTheDocument();
  });

  it("接线记录和映射对不上时，不改端口也能保存，按映射更新记录", async () => {
    replies["GET /options"] = () => ({ body: { ...options, wiring_mismatch: "Signal Output / V 未连到Y 小场线圈" } });
    open();
    expect((await port()).value).toBe("mfli|signal_output|0");
    expect(screen.getByText(/接线记录和映射对不上：Signal Output \/ V 未连到Y 小场线圈/)).toBeInTheDocument();
    await waitFor(() => expect(saveButton()).toBeEnabled());
    expect(sent("POST")[0].body).toMatchObject({ device_id: "mfli", coil: "cos-y", loop: "y-mfli", setup_id: "default" });
  });

  it("选端口后显示改动、拔插清单与实验增减，保存后保留清单直到关闭", async () => {
    const { onClose, onSaved } = open();
    choose(await port(), "dg_xy|channel|2");
    expect(await screen.findByText("王湾xy / CH2 Output ↔ Y 小场线圈 / 驱动输入")).toBeInTheDocument();
    expect(screen.getByText("MFLI 锁相放大器 / V ↔ Y 小场线圈 / 驱动输入")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "换过去后不再满足的实验（1）" })).toBeInTheDocument();
    expect(screen.getByText("Y 外触发实验")).toBeInTheDocument();
    expect(screen.getByText("映射说明文字不会自动改")).toBeInTheDocument();
    const change: DriveChange = {
      device_id: "dg_xy", endpoint: { kind: "channel", index: 2 }, coil: "cos-y", loop: "y-mfli", new_loop: null,
      setup_id: "default", mapping_revision: "m1", wiring_revision: "w1", coils_revision: "c1",
    };
    expect(sent("POST").map(call => call.body)).toEqual([change]);

    fireEvent.click(saveButton());
    expect(await screen.findByRole("status")).toHaveTextContent("请按下面的清单实际拔插线；拔插前先确认相关输出已关闭");
    expect(sent("PUT")).toEqual([{ method: "PUT", path: BASE, body: change }]);
    expect(screen.getByText("王湾xy / CH2 Output ↔ Y 小场线圈 / 驱动输入")).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "完成" }));
    expect(onSaved).toHaveBeenCalledOnce();
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("校验不过时列出原因并禁止保存", async () => {
    replies["POST /preview"] = () => ({ body: { errors: ["同机组 xy_am 的成员必须绑定同一设备", "第二条"] } });
    open();
    choose(await port(), "dg_xy|channel|2");
    const alert = await screen.findByRole("alert");
    expect(within(alert).getAllByRole("listitem").map(item => item.textContent)).toEqual(["同机组 xy_am 的成员必须绑定同一设备", "第二条"]);
    expect(saveButton()).toBeDisabled();
    expect(screen.queryByText("将写入的改动")).not.toBeInTheDocument();
  });

  it("新回路要写名称与来源，阻值留空按未知提交", async () => {
    open();
    choose(await port(), "dg_xy|channel|2");
    choose(screen.getByLabelText("回路"), "__new__");
    expect(screen.getByText("请填写新回路的名称与来源说明。")).toBeInTheDocument();
    choose(screen.getByLabelText("回路名称"), " Y 新回路 ");
    choose(screen.getByLabelText("来源说明"), "用户口述");
    choose(screen.getByLabelText("元件 1 阻值（Ω）"), "五十");
    expect(screen.getByText(/阻值请填非负数字/)).toBeInTheDocument();
    choose(screen.getByLabelText("元件 1 阻值（Ω）"), "50");
    fireEvent.click(screen.getByRole("button", { name: "添加元件" }));
    expect(screen.getByText(/请给每个串联元件写名称/)).toBeInTheDocument();
    choose(screen.getByLabelText("元件 2 名称"), "接头");
    await waitFor(() => expect(saveButton()).toBeEnabled());
    expect(sent("POST").at(-1)!.body).toMatchObject({
      loop: null, new_loop: { label: "Y 新回路", note: "用户口述", series: [{ name: "串联电阻", ohm: 50 }, { name: "接头", ohm: null }] } });
    fireEvent.click(screen.getByRole("button", { name: "删除元件 2" }));
    // 内容变了，旧预览不再适用，重新核对前不能保存。
    expect(saveButton()).toBeDisabled();
    await waitFor(() => expect(saveButton()).toBeEnabled());
    expect(sent("POST").at(-1)!.body!.new_loop!.series).toHaveLength(1);
  });

  it("候选线圈须先选定；没标线圈的物理量不显示线圈与回路", async () => {
    replies["GET /options"] = () => ({ body: {
      ...options, current: { ...options.current, coils: ["hh-y", "cos-y"] }, coils: options.coils!.map(item => ({ ...item, current: true })),
    } });
    open();
    choose(await port(), "dg_xy|channel|2");
    expect(screen.getByText("请选定所接的线圈。")).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "亥姆霍兹线圈 y（候选）" })).toBeInTheDocument();
    choose(screen.getByLabelText("所接线圈"), "hh-y");
    await waitFor(() => expect(saveButton()).toBeEnabled());
    expect(sent("POST")[0].body!.coil).toBe("hh-y");
    cleanup();

    replies["GET /options"] = () => ({ body: { ...options, current: { ...options.current, coils: [], loop: null }, coils: [], loops: [] } });
    open();
    choose(await port(), "dg_xy|channel|2");
    expect(screen.queryByLabelText("所接线圈")).not.toBeInTheDocument();
    await waitFor(() => expect(saveButton()).toBeEnabled());
    expect(sent("POST").at(-1)!.body).toMatchObject({ coil: null, loop: null, new_loop: null });
  });

  it("修订过期时重新读取并保留已选内容", async () => {
    replies["PUT "] = () => ({ status: 409, code: "revision_conflict", body: { detail: "接线清单已被其他操作修改" } });
    const { onSaved } = open();
    choose(await port(), "dg_xy|channel|2");
    await waitFor(() => expect(saveButton()).toBeEnabled());
    fireEvent.click(saveButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("接线清单已被其他操作修改");
    replies["GET /options"] = () => ({ body: { ...options, wiring_revision: "w2" } });
    replies["PUT "] = () => ({ body: preview });
    fireEvent.click(screen.getByRole("button", { name: "重新读取" }));
    await waitFor(() => expect(sent("POST").at(-1)!.body!.wiring_revision).toBe("w2"));
    await waitFor(() => expect(saveButton()).toBeEnabled());
    expect((await port()).value).toBe("dg_xy|channel|2");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(saveButton());
    expect(await screen.findByRole("status")).toBeInTheDocument();
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("任务占用时提示并可直接重试保存", async () => {
    replies["PUT "] = () => ({ status: 409, code: "hardware_busy", body: { detail: "硬件任务运行期间不能换端口" } });
    open();
    choose(await port(), "dg_xy|channel|2");
    await waitFor(() => expect(saveButton()).toBeEnabled());
    fireEvent.click(saveButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("硬件任务运行期间不能换端口");
    expect(screen.queryByRole("button", { name: "重新读取" })).not.toBeInTheDocument();
    replies["PUT "] = () => ({ body: preview });
    fireEvent.click(saveButton());
    expect(await screen.findByRole("button", { name: "完成" })).toBeInTheDocument();
  });

  it("不支持的端点只说明原因；读取失败可重试", async () => {
    replies["GET /options"] = () => ({ status: 409, code: "drive_not_reassignable", body: { detail: "请到「仪器控制 → 物理量映射」修改" } });
    const { onClose } = open();
    expect(await screen.findByRole("alert")).toHaveTextContent("物理量映射");
    expect(screen.queryByRole("button", { name: "保存记录" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "重新读取" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(onClose).toHaveBeenCalledOnce();
    cleanup();

    replies["GET /options"] = () => ({ status: 500, body: { detail: "配置读取失败" } });
    open();
    expect(await screen.findByRole("alert")).toHaveTextContent("配置读取失败");
    replies["GET /options"] = () => ({ body: options });
    fireEvent.click(screen.getByRole("button", { name: "重新读取" }));
    expect((await port()).value).toBe("mfli|signal_output|0");
  });

  it("迟到的旧预览不覆盖当前选择", async () => {
    let release: (value: Reply) => void = () => {};
    replies["POST /preview"] = body => body?.device_id === "hf2"
      ? new Promise<Reply>(resolve => { release = resolve; })
      : { body: preview };
    open();
    const select = await port();
    choose(select, "hf2|signal_output|1");
    await waitFor(() => expect(sent("POST")).toHaveLength(1));
    choose(select, "dg_xy|channel|2");
    await waitFor(() => expect(saveButton()).toBeEnabled());
    await act(async () => release({ body: { errors: ["旧结果"] } }));
    expect(screen.queryByText("旧结果")).not.toBeInTheDocument();
    expect(saveButton()).toBeEnabled();
  });

  it("Esc 关闭且不保存，焦点限制在对话框内并在关闭后还原", async () => {
    const trigger = document.createElement("button");
    document.body.append(trigger);
    trigger.focus();
    const { onClose, onSaved, unmount } = open();
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveFocus();
    const select = await port();
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(screen.getByRole("button", { name: "取消" })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: "Tab" });
    expect(select).toHaveFocus();
    fireEvent.keyDown(select, { key: "Escape" });
    expect(onClose).toHaveBeenCalledOnce();
    expect(onSaved).not.toHaveBeenCalled();
    expect(sent("PUT")).toHaveLength(0);
    unmount();
    expect(trigger).toHaveFocus();
    trigger.remove();
  });
});
