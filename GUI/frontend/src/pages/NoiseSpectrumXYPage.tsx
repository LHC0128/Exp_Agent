import type { ParameterValue, ParameterValues } from "../types/api";
import { NoiseSpectrumXYResult } from "../components/NoiseSpectrumXY/ResultPanels";
import { historyParameterValues } from "./experimentHelpers";
import { WorkflowExperimentPage } from "./WorkflowExperimentPage";

const ID = "noise-spectrum-xy";
const OLD_WELCH_NOTICE = "旧 Welch 每段点数不再填回；新采集仅按表单中的频率格间距自动分段。历史重新分析保留旧规则。";

const derivedText = (value: ParameterValue | undefined) =>
  typeof value === "number" || typeof value === "string" ? String(value) : "—";
const derivedFixed = (value: ParameterValue | undefined, digits: number) =>
  typeof value === "number" ? value.toFixed(digits) : "—";

function WelchPreview({ derived, error }: { derived: ParameterValues; error: string }) {
  const message = error || (typeof derived.error === "string" ? derived.error : "");
  return (
    <div className="xy-workflow-preview" aria-label="Welch 分段预览" aria-live="polite">
      <h3>Welch 分段预览（只读）</h3>
      {message ? <p className="alert error">{message}</p> : <>
        <p>预计每段点数：{derivedText(derived.nperseg)}；
          每点平均段数：{derivedText(derived.segments_per_point)}（50% 重叠，非独立段数）。</p>
        <p>预计频率格间距：{derivedFixed(derived.bin_width_hz, 3)} Hz；
          扫描采集与等待约 {derivedFixed(derived.scan_seconds, 1)} 秒。</p>
      </>}
    </div>
  );
}

export function NoiseSpectrumXYPage() {
  return <WorkflowExperimentPage experimentId={ID} eyebrow="MEASUREMENT · XY SINE"
    renderResult={value => <NoiseSpectrumXYResult value={value} />}
    renderPreview={({ derived, derivedError }) => <WelchPreview derived={derived} error={derivedError} />}
    fillBack={({ summary, fields }) => ({
      values: historyParameterValues(fields, summary.parameters),
      notice: Object.hasOwn(summary.parameters, "HF2_NPERSEG") ? OLD_WELCH_NOTICE : undefined,
    })} />;
}
