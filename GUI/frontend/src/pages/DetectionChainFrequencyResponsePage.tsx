import { ArtifactLinks, ResultFigures, RunResultHeader } from "../components/workflow/RunResult";
import { WorkflowExperimentPage, type WorkflowRunSummary } from "./WorkflowExperimentPage";

const ID = "detection-chain-frequency-response";

type Summary = WorkflowRunSummary & {
  failure_reason?: string;
  temperature_control?: { control_source?: string; actual_temperature_c?: number | null } | null;
};

function Result({ value }: { value: Summary }) {
  const artifacts = value.artifacts ?? {};
  return <div className="zaw-latest">
    <RunResultHeader strong runId={value.run_id} timestamp={value.timestamp}
      completionStatus={value.completion_status} analysisStatus={value.analysis_status} />
    {value.temperature_control?.control_source === "external_software" &&
      <p className="alert">外部温控：程序未设置或检测温度，请确认外部软件维持目标温度。</p>
    }
    {value.failure_reason && <div className="alert error">{value.failure_reason}</div>}
    {value.analysis_error && <div className="alert error">{value.analysis_error}</div>}
    <ResultFigures artifacts={artifacts} replaceCharts={false}
      figures={[{ name: "frequency_response.png", caption: "探测链路频率响应", alt: "频率响应曲线" }]} />
    {!artifacts["frequency_response.png"] && <p className="zaw-empty">本次运行暂无结果图。</p>}
    <ArtifactLinks artifacts={artifacts} names={["analysis_results.npz"]} />
  </div>;
}

export function DetectionChainFrequencyResponsePage() {
  return <WorkflowExperimentPage experimentId={ID} eyebrow="CALIBRATION · FREQUENCY"
    renderResult={summary => <Result value={summary as Summary} />} />;
}
