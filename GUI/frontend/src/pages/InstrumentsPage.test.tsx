import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import { InstrumentsPage } from "./InstrumentsPage";

vi.mock("../components/instruments/DeviceLibraryView", () => ({ DeviceLibraryView: () => <p>设备库内容</p> }));
vi.mock("../components/instruments/PhysicalMappingsView", () => ({ PhysicalMappingsView: () => <p>物理量映射内容</p> }));
vi.mock("../components/setups/SetupsView", () => ({ SetupsView: () => <p>装置内容</p> }));

function Where() { const { pathname, search } = useLocation(); return <p>到了 {pathname}{search}</p>; }
const open = (path: string) => render(<MemoryRouter initialEntries={[path]}><Routes>
  <Route path="/instruments" element={<InstrumentsPage />} /><Route path="/topology" element={<Where />} />
</Routes></MemoryRouter>);
afterEach(cleanup);

it.each([
  ["/instruments", "/topology"],
  ["/instruments?view=control", "/topology"],
  ["/instruments?view=control&target=probe_laser", "/topology?target=probe_laser"],
])("旧地址 %s 跳到 %s", (from, to) => {
  open(from);
  expect(screen.getByText(`到了 ${to}`)).toBeInTheDocument();
});

it.each([["library", "设备库"], ["mapping", "物理量映射"], ["setups", "装置"]])("view=%s 打开「%s」，没有设备控制", (view, label) => {
  open(`/instruments?view=${view}`);
  expect(screen.getByRole("heading", { name: "设备配置", level: 1 })).toBeInTheDocument();
  expect(screen.getByText(`${label}内容`)).toBeInTheDocument();
  expect(screen.getByRole("link", { current: "page" })).toHaveTextContent(label);
  expect(screen.getByRole("link", { name: "设备端口建档" })).toHaveAttribute("href", "/instruments/ports");
  expect(screen.queryByText("设备控制")).not.toBeInTheDocument();
});
