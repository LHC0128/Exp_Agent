import type { ControlTarget, DeviceSnapshot } from "../../types/api";
import { CurrentSourceEditor } from "./CurrentSourceEditor";
import { GeneratorEditor } from "./GeneratorEditor";
import { Hf2Editor } from "./Hf2Editor";
import { LaserEditor } from "./LaserEditor";
import { LockinOutputEditor } from "./LockinOutputEditor";
import { ScopeEditor } from "./ScopeEditor";
import { TecEditor } from "./TecEditor";
import type { ControlTargets } from "./useControlTargets";

const UNITS: Partial<Record<ControlTarget["kind"], string>> = { current_source: "mA", tec: "°C" };

/** 安全限值文字；没登记完整时不写。 */
export function limitText({ safety, kind }: ControlTarget): string | undefined {
  return safety.min != null && safety.max != null ? `${safety.min} ～ ${safety.max} ${UNITS[kind] ?? "V"}` : undefined;
}

/** 一路写入失败的原因；留到这一路写成功或用户点掉。name 在不挨着这一路显示时写明是哪一路。 */
export function WriteError({ target, controls, name }: { target: string; controls: ControlTargets; name?: string }) {
  const text = controls.writeErrors[target];
  if (!text) return null;
  return <div className="alert error write-error" role="alert"><span>{name && `${name}：`}没写成功。{text}</span>
    <button type="button" className="secondary" onClick={() => controls.dismiss(target)}>知道了</button></div>;
}

/** 按回读到的仪器类型选编辑器。compact 用在窄栏：信号源只露出频率、幅度和偏置，其余折叠。 */
export function ControlTargetEditor({ target, snapshot, controls, compact }: { target: ControlTarget; snapshot: DeviceSnapshot; controls: ControlTargets; compact?: boolean }) {
  const common = controls.editorProps(target);
  switch (snapshot.type) {
    case "SDS": return <ScopeEditor snapshot={snapshot} {...common} />;
    case "GS200": case "6221": return <CurrentSourceEditor snapshot={snapshot} {...common} />;
    case "DLC_PRO": return <LaserEditor snapshot={snapshot} {...common} />;
    case "TEC103": return <TecEditor snapshot={snapshot} {...common} />;
    case "HF2": case "MFLI": return <Hf2Editor snapshot={snapshot} {...common} />;
    case "LOCKIN_SIGNAL_OUTPUT": return <LockinOutputEditor snapshot={snapshot} limitText={limitText(target)} {...common} />;
    case "DG4000": case "DG900": return <GeneratorEditor snapshot={snapshot} limitText={limitText(target)} compact={compact} {...common} />;
    default: return null;
  }
}
