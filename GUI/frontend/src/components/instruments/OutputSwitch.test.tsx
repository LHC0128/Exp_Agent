import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { changeText } from "../units";
import { OutputSwitch } from "./OutputSwitch";

afterEach(cleanup);

it("关闭输出点一下就发出", () => {
  const onSet = vi.fn();
  render(<OutputSwitch on openWith="5 kHz" onSet={onSet} />);
  fireEvent.click(screen.getByRole("button", { name: "关闭输出" }));
  expect(onSet).toHaveBeenCalledExactlyOnceWith(false);
});

it("打开输出先写明数值，确认后才发出；取消不发出", () => {
  const onSet = vi.fn();
  render(<OutputSwitch on={false} openWith="5 kHz · 0.2 Vpp" onSet={onSet} />);
  fireEvent.click(screen.getByRole("button", { name: "打开输出" }));
  expect(screen.getByRole("group", { name: "确认打开输出" })).toHaveTextContent("将以 5 kHz · 0.2 Vpp 打开输出");
  expect(onSet).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  expect(screen.queryByRole("group")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "打开输出" }));
  fireEvent.click(screen.getByRole("button", { name: "确认打开" }));
  expect(onSet).toHaveBeenCalledExactlyOnceWith(true);
});

it("没有能打开的数值时打开按钮不可用，确认中途数值失效会收回确认", () => {
  const view = render(<OutputSwitch on={false} openWith="5 kHz" onSet={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: "打开输出" }));
  view.rerender(<OutputSwitch on={false} onSet={vi.fn()} />);
  expect(screen.queryByRole("button", { name: "确认打开" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "打开输出" })).toBeDisabled();
});

it("确认后立即收起；确认中途要打开的数值变了也收起", () => {
  const onSet = vi.fn();
  const view = render(<OutputSwitch on={false} openWith="0.2 Vpp" onSet={onSet} />);
  fireEvent.click(screen.getByRole("button", { name: "打开输出" }));
  fireEvent.click(screen.getByRole("button", { name: "确认打开" }));
  expect(screen.queryByRole("group")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "打开输出" }));
  view.rerender(<OutputSwitch on={false} openWith="8 Vpp" onSet={onSet} />);
  expect(screen.queryByRole("group")).not.toBeInTheDocument();
  expect(onSet).toHaveBeenCalledOnce();
});

it("改动两边单位相同时只写一次单位", () => {
  expect(changeText({ name: "频率", from: "5 kHz", to: "6 kHz" })).toBe("频率 5 → 6 kHz");
  expect(changeText({ name: "频率", from: "500 Hz", to: "6 kHz" })).toBe("频率 500 Hz → 6 kHz");
  expect(changeText({ name: "波形", from: "正弦", to: "直流" })).toBe("波形 正弦 → 直流");
});
