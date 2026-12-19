import { Link, Navigate, useSearchParams } from "react-router-dom";

import { ConfigTabs } from "../components/instruments/ConfigTabs";
import { DeviceLibraryView } from "../components/instruments/DeviceLibraryView";
import { PhysicalMappingsView } from "../components/instruments/PhysicalMappingsView";
import { PageHead } from "../components/PageHead";
import { SetupsView } from "../components/setups/SetupsView";

/** 设备配置：设备库、物理量映射和装置。原来的设备控制页已并入装置拓扑，旧地址带着选中的那一路跳过去。 */
export function InstrumentsPage() {
  const [params] = useSearchParams();
  const view = params.get("view"), target = params.get("target");
  if (view !== "library" && view !== "mapping" && view !== "setups") {
    return <Navigate to={`/topology${target ? `?target=${encodeURIComponent(target)}` : ""}`} replace />;
  }
  return (
    <>
      <PageHead eyebrow="CONFIG" title="设备配置" description="登记有哪些仪器、物理量接到哪个端口、有哪几套装置。读数和改输出在装置拓扑里。"
        action={<Link to="/topology">返回装置拓扑</Link>} />
      <ConfigTabs current={view} />
      {view === "library" ? <DeviceLibraryView /> : view === "mapping" ? <PhysicalMappingsView /> : <SetupsView />}
    </>
  );
}
