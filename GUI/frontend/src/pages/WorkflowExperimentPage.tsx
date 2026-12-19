import { useEffect, useState, type Dispatch, type ReactNode, type SetStateAction } from "react";
import { ExperimentViewTabs, type ExperimentView } from "../components/ExperimentViewTabs";

import { api } from "../api";
import { useJobActivity } from "../components/JobActivity";
import { JobView } from "../components/JobView";
import { WorkflowPanel, type XYSession } from "../components/workflow/WorkflowPanel";
import { LatestResultPanel, RunControls, useRunControls } from "../components/workflow/RunControls";
import { RunHistoryView, useRunHistory } from "../components/workflow/RunHistory";
import { HistoryCharts } from "../components/HistoryCharts";
import { DefaultRunResult } from "../components/workflow/RunResult";
import { InteractiveChart, type WorkflowChart } from "../components/InteractiveChart";
import { PageHead } from "../components/PageHead";
import { useExperimentTask } from "../components/experimentNavigation";
import { useExperimentSetup } from "../components/workflow/useExperimentSetup";
import { useAnalysisRuns } from "../components/workflow/useAnalysisRuns";
import { useParameterGuard } from "../components/NavigationGuard";
import type { ExperimentDefinition, Job, ParameterValues, SchemaField } from "../types/api";
import type { components } from "../types/openapi";
import { historyParameterValues, sameParameterLayout } from "./experimentHelpers";
import "./zawClosedLoop.css";

export type WorkflowRunItem = components["schemas"]["WorkflowRunListEntry"];
export type WorkflowRunSummary = Omit<components["schemas"]["WorkflowRunSummary"], "parameters" | "charts"> & {
  parameters: ParameterValues;
  charts?: Record<string, WorkflowChart>;
};
export type FillBackResult = { values: ParameterValues; notice?: string };
export type FillBackContext = { summary: WorkflowRunSummary; fields: SchemaField[]; values: ParameterValues };
export type RenderPreviewContext = {
  derived: ParameterValues; derivedError: string; values: ParameterValues;
  setValues: Dispatch<SetStateAction<ParameterValues>>; fields: SchemaField[]; busy: boolean;
};
export type RenderLatestContext = {
  latest?: WorkflowRunSummary; job?: Job; session?: XYSession; openRun: (runId: string) => void;
};
export type RenderHistoryContext = {
  fields: SchemaField[]; setValues: Dispatch<SetStateAction<ParameterValues>>;
  openRunTab: (runId?: string) => void; analysisJob?: Job;
  setAnalysisJob: Dispatch<SetStateAction<Job | undefined>>; busy: boolean;
};
type Props = {
  experimentId: string;
  /** 路由层已读取的实验定义；传入后不重复请求定义接口。 */
  initialDefinition?: ExperimentDefinition;
  analysisParameterPrefix?: string; analysisParameterKeys?: Record<string, string>;
  /** 按 `/workflow` 清单推导分析选项映射（prefix=""，键名恒等）；自动页启用。 */
  deriveAnalysisOptions?: boolean;
  normalizeParameters?: (values: ParameterValues) => ParameterValues;
  renderResult?: (summary: WorkflowRunSummary) => ReactNode;
  hasAnalysis?: boolean;
  /** 页头小标题，默认 "EXPERIMENT"。 */
  eyebrow?: string;
  /** 交给流程图与参数表单前的字段变换；保存与历史参数表仍用原始 fields。 */
  mapFields?: (fields: SchemaField[], values: ParameterValues) => SchemaField[];
  /** 替换默认“派生预览”；提供时 /derive 失败写入 derivedError，不写页面级错误条。 */
  renderPreview?: (ctx: RenderPreviewContext) => ReactNode;
  /** 启动按钮文字，默认“预检并运行实验”。 */
  startLabel?: string;
  /** 替换默认填回内容（默认为 historyParameterValues）；返回的 values 合并进当前参数，可只含需要写入的键。 */
  fillBack?: (ctx: FillBackContext) => FillBackResult | Promise<FillBackResult>;
  /** 分析对象候选的过滤；默认不过滤。 */
  analysisRunFilter?: (run: WorkflowRunItem) => boolean;
  /** 替换“最近一次结果”区内容（标题框架保留）。 */
  renderLatest?: (ctx: RenderLatestContext) => ReactNode;
  /** 逃生口：替换整个历史 Tab 主体。 */
  renderHistory?: (ctx: RenderHistoryContext) => ReactNode;
};
const identity = (values: ParameterValues) => values;
const active = (job?: Job) => Boolean(job && ["queued", "running"].includes(job.status));
export function WorkflowExperimentPage({ experimentId, initialDefinition,
  analysisParameterPrefix, analysisParameterKeys, deriveAnalysisOptions, normalizeParameters = identity,
  renderResult, hasAnalysis = true, eyebrow = "EXPERIMENT", mapFields, renderPreview,
  startLabel, fillBack, analysisRunFilter, renderLatest, renderHistory }: Props) {
  const BASE = `/api/experiments/${experimentId}`;
  const [tab, setTab] = useState<ExperimentView>("run");
  const [job, setJob] = useState<Job>();
  const [analysisJob, setAnalysisJob] = useState<Job>();
  const [session, setSession] = useState<XYSession>();
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<ParameterValues>({});
  const [derivedError, setDerivedError] = useState("");
  // 定义、字段、默认参数与布局由共享 hook 读取；刷新页面后恢复进行中的运行与重新分析。
  const { definition, fields, setFields, values, setValues, layout, setLayout, savedLayout, setSavedLayout } =
    useExperimentSetup({ experimentId, initialDefinition, normalizeParameters, setError,
      recover: [{ apply: setJob }, { kind: "analysis", apply: setAnalysisJob }] });
  const { hardwareBusy } = useJobActivity();
  const controls = useRunControls({ experimentId, values, layout, setError, setJob,
    onSaved: (schema, confirmed) => { setSavedLayout(confirmed); setFields(schema.fields); } });
  const { starting, saving, setStarting, setNotice } = controls;
  const jobActive = active(job);
  const analysisActive = active(analysisJob);
  const live = Boolean(session && session.status !== "closed");
  const parametersBusy = jobActive && (!live || session?.status !== "waiting" || Boolean(session?.pending_request));
  const history = useRunHistory<WorkflowRunItem, WorkflowRunSummary>({ experimentId,
    reloadKeys: [job?.status, analysisJob?.status], setError });
  const { analysisRuns, loadAnalysisRuns } = useAnalysisRuns({ experimentId, enabled: hasAnalysis,
    refreshKey: JSON.stringify([history.refreshKey, job?.status, analysisJob?.status]), setError });
  useParameterGuard(fields, values, layout, savedLayout, live ? session?.parameters as ParameterValues : undefined);
  useExperimentTask({ ready: fields.length > 0, setTab, setJob, setAnalysisJob, setSelectedId: history.setSelectedId });
  const result = (summary: WorkflowRunSummary) => renderResult
    ? <><HistoryCharts charts={summary.charts} experimentId={experimentId} runId={summary.run_id} />{renderResult(summary)}</>
    : <DefaultRunResult summary={summary} hasAnalysis={hasAnalysis} experimentId={experimentId} />;
  const formFields = mapFields ? mapFields(fields, values) : fields;
  const busy = parametersBusy || starting || saving;
  const historyBusy = jobActive || starting || live;
  const openRun = (runId: string) => { history.setSelectedId(runId); setTab("history"); };
  const openRunTab = (runId?: string) => { if (runId) history.setSelectedId(runId); setTab("run"); };

  useEffect(() => {
    if (!fields.length) return;
    let disposed = false;
    const timer = window.setTimeout(() => {
      void api<{ values: ParameterValues }>(`${BASE}/derive`, {
        method: "POST", body: JSON.stringify({ parameters: values }),
      }).then(data => {
        if (disposed) return;
        setDerivedError("");
        setPreview(data.values ?? {});
        setValues(current => {
          const readOnly = fields.filter(field => field.read_only && field.name in (data.values ?? {}));
          if (!readOnly.some(field => JSON.stringify(current[field.name]) !== JSON.stringify(data.values[field.name]))) return current;
          return { ...current, ...Object.fromEntries(readOnly.map(field => [field.name, data.values[field.name]])) };
        });
      }).catch(reason => {
        if (disposed) return;
        const message = `派生预览失败：${String(reason)}`;
        if (renderPreview) setDerivedError(message); else setError(message);
      });
    }, 200);
    return () => { disposed = true; window.clearTimeout(timer); };
  }, [BASE, fields, values]);

  const reanalyze = async (id: string) => {
    setStarting(true); setError("");
    try {
      setAnalysisJob(await api<Job>(`/api/runs/${encodeURIComponent(id)}/analyze`, {
        method: "POST", body: JSON.stringify({ experiment_id: experimentId }),
      }));
    } catch (reason) { setError(String(reason)); }
    finally { setStarting(false); }
  };

  const applyFillBack = async (selected: WorkflowRunSummary) => {
    if (!fillBack) {
      setValues(current => normalizeParameters({ ...current, ...historyParameterValues(fields, selected.parameters) }));
      setTab("run");
      return;
    }
    setError(""); setStarting(true);
    try {
      const outcome = await fillBack({ summary: selected, fields, values });
      // 与默认填回一致：返回值合并进当前参数，未返回的字段保留当前值。
      setValues(current => normalizeParameters({ ...current, ...outcome.values }));
      setNotice(outcome.notice ?? "");
      setTab("run");
    } catch (reason) { setError(String(reason)); }
    finally { setStarting(false); }
  };

  const runs = analysisRunFilter ? analysisRuns.filter(analysisRunFilter) : analysisRuns;

  return <>
    <PageHead eyebrow={eyebrow} title={definition?.title ?? "正在载入实验"} description={definition?.description ?? "读取实验定义与运行记录。"} experiment={definition} />
    {error && <div className="alert error" role="alert">{error}</div>}
    <ExperimentViewTabs experimentId={experimentId} wiringTarget={definition?.wiring_target} value={tab} onChange={setTab} />
    <div id={`${experimentId}-panel-run`} role="tabpanel" aria-labelledby={`${experimentId}-tab-run`} hidden={tab !== "run"}>
      <WorkflowPanel experimentId={experimentId}
        analysisParameterPrefix={analysisParameterPrefix} analysisParameterKeys={analysisParameterKeys}
        deriveAnalysisOptions={deriveAnalysisOptions}
        normalizeParameters={normalizeParameters} enabled={fields.length > 0} fields={formFields}
        layout={layout} setLayout={setLayout} setNotice={setNotice} parametersDisabled={busy}
        values={values} setValues={setValues} session={session} setSession={setSession} job={job} setJob={setJob}
        analysisJob={analysisJob} setAnalysisJob={setAnalysisJob} hardwareBusy={hardwareBusy}
        onRequestAnalysisRuns={loadAnalysisRuns}
        runs={runs} setError={setError} onRefresh={history.reload}>
        <RunControls controls={controls} canEdit={!parametersBusy && fields.length > 0}
          canStart={!jobActive && !hardwareBusy && !analysisActive && fields.length > 0}
          layoutDirty={!sameParameterLayout(layout, savedLayout)} hardwareBusyNote={hardwareBusy && !jobActive}
          job={job} onJobUpdate={setJob} startLabel={startLabel}
          preview={renderPreview ? renderPreview({ derived: preview, derivedError, values, setValues, fields, busy })
            : Object.keys(preview).length > 0 && <details className="xy-workflow-preview"><summary>派生参数</summary>
              <dl>{Object.entries(preview).map(([name, value]) => <div key={name}><dt>{formFields.find(field => field.name === name)?.label ?? name}</dt><dd>{String(value)}</dd></div>)}</dl>
            </details>} />
      </WorkflowPanel>
      {renderLatest
        ? <section className="zaw-panel zaw-panel-result">
          <div className="zaw-panel-head"><h2>最近一次结果</h2></div>
          {renderLatest({ latest: history.latest, job, session, openRun })}
        </section>
        : <LatestResultPanel latest={history.latest} render={result} onOpen={openRun} />}
    </div>
    <div id={`${experimentId}-panel-history`} role="tabpanel" aria-labelledby={`${experimentId}-tab-history`} hidden={tab !== "history"}>
      {renderHistory
        ? renderHistory({ fields, setValues, openRunTab, analysisJob, setAnalysisJob, busy: historyBusy })
        : <RunHistoryView history={history} fields={fields} renderResult={result}
          fillBack={{ disabled: historyBusy, onClick: selected => void applyFillBack(selected) }}
          reanalyze={hasAnalysis ? { disabled: selected => starting || jobActive || analysisActive
            || ["running", "acquired"].includes(selected.completion_status),
            onClick: selected => void reanalyze(selected.run_id) } : undefined} />}
    </div>
    <JobView job={analysisJob} onUpdate={setAnalysisJob} />
  </>;
}
