import { preflightMessage, type PreflightResult } from "./experimentHelpers";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api } from "../api";
import { experimentPageRoutes } from "./experimentPageRegistry";
import { WorkflowExperimentPage } from "./WorkflowExperimentPage";
import { automaticAnalysisOptionsProps } from "../components/workflow/analysisOptions";
import { ExperimentParameterGroups } from "../components/ExperimentParameterGroups";
import { useJobActivity } from "../components/JobActivity";
import { JobView } from "../components/JobView";
import { PageHead } from "../components/PageHead";
import { ExperimentViewTabs, type ExperimentView } from "../components/ExperimentViewTabs";
import { ExperimentNavigation, recoverableJob, useExperimentTask, useRequestedJobId } from "../components/experimentNavigation";
import { useParameterGuard, useUnsavedChanges } from "../components/NavigationGuard";
import { Status } from "../components/Status";
import { defaultParameterLayout, loadLocalParameterLayout, validatedParameterLayout } from "./experimentHelpers";
import type {
  ExperimentDefinition,
  ExperimentSchema,
  Job,
  JobSummary,
  ParameterLayout,
  ParameterValue,
  ParameterValues,
  SchemaField,
} from "../types/api";

export function ExperimentPage() {
  return <ExperimentNavigation><ExperimentRoute /></ExperimentNavigation>;
}

function ExperimentRoute() {
  const { experimentId } = useParams();
  if (!experimentId) return <GenericExperimentPage />;
  const route = experimentPageRoutes[experimentId];
  return route ? route() : <AutomaticExperimentPage experimentId={experimentId} />;
}

/** 未登记自定义页的实验走自动工作流页；归档旧实验保留通用归档卡片。 */
function AutomaticExperimentPage({ experimentId }: { experimentId: string }) {
  const [loaded, setLoaded] = useState<{ id: string; definition: ExperimentDefinition }>();
  const [failure, setFailure] = useState<{ id: string; message: string }>();
  useEffect(() => {
    let disposed = false;
    setLoaded(undefined); setFailure(undefined);
    api<ExperimentDefinition>(`/api/experiments/${experimentId}`).then((definition) => {
      if (!disposed) setLoaded({ id: experimentId, definition });
    }).catch((reason) => {
      if (!disposed) setFailure({ id: experimentId, message: String(reason) });
    });
    return () => { disposed = true; };
  }, [experimentId]);
  if (failure?.id === experimentId) return <div className="alert error" role="alert">{failure.message}</div>;
  const definition = loaded?.id === experimentId ? loaded.definition : undefined;
  if (!definition) return null;
  if (definition.archived) return <GenericExperimentPage initialDefinition={definition} />;
  return <WorkflowExperimentPage experimentId={experimentId} initialDefinition={definition}
    {...automaticAnalysisOptionsProps(experimentId)} />;
}

export function GenericExperimentPage({ initialDefinition }: { initialDefinition?: ExperimentDefinition } = {}) {
  const { experimentId = "static-sensitivity" } = useParams();
  const layoutKey = `exp-agent:${experimentId}:parameter-layout`;
  const collapsedKey = `exp-agent:${experimentId}:advanced-collapsed`;
  const [tab, setTab] = useState<ExperimentView>("run");
  const [definition, setDefinition] = useState<ExperimentDefinition | undefined>(initialDefinition);
  const [fields, setFields] = useState<SchemaField[]>([]);
  const [values, setValues] = useState<ParameterValues>({});
  const [layout, setLayout] = useState<ParameterLayout>({ basic: [], advanced: [] });
  const [savedLayout, setSavedLayout] = useState<ParameterLayout>({ basic: [], advanced: [] });
  const [advancedCollapsed, setAdvancedCollapsed] = useState(() => window.localStorage.getItem(collapsedKey) !== "false");
  const [preflight, setPreflight] = useState<PreflightResult>();
  const [defaultsStatus, setDefaultsStatus] = useState<{ ok: boolean; message: string }>();
  const [schemaError, setSchemaError] = useState("");
  const [savingDefaults, setSavingDefaults] = useState(false);
  const [starting, setStarting] = useState(false);
  const [actionError, setActionError] = useState("");
  const [job, setJob] = useState<Job>();
  const { hardwareBusy, activeJobs } = useJobActivity();
  useParameterGuard(fields, values, layout, savedLayout);
  useExperimentTask({ ready: fields.length > 0, setTab, setJob });
  const requestedJobId = useRequestedJobId();

  useEffect(() => {
    let disposed = false;
    setDefinition(initialDefinition); setFields([]); setJob(undefined); setPreflight(undefined);
    setDefaultsStatus(undefined); setSchemaError(""); setActionError("");
    if (initialDefinition?.archived) return () => { disposed = true; };
    const definitionRequest = initialDefinition
      ? Promise.resolve(initialDefinition)
      : api<ExperimentDefinition>(`/api/experiments/${experimentId}`);
    definitionRequest.then(async (definitionValue) => {
      if (disposed) return;
      setDefinition(definitionValue);
      if (definitionValue.archived) return;
      const schema = await api<ExperimentSchema>(`/api/experiments/${experimentId}/schema`);
      if (disposed) return;
      const savedLayout = schema.parameter_layout_saved
        ? validatedParameterLayout(schema.fields, schema.parameter_layout)
        : undefined;
      setFields(schema.fields);
      const initial = Object.fromEntries(schema.fields.map((item) => [item.name, item.default]));
      setValues(initial);
      const initialLayout = savedLayout || (
        schema.parameter_layout_saved
          ? defaultParameterLayout(schema.fields)
          : loadLocalParameterLayout(schema.fields, layoutKey)
      );
      setLayout(initialLayout); setSavedLayout(initialLayout);
      // 页面加载时仅刷新只读派生字段显示（如共同触发频率），不覆盖可编辑参数。
      api<{ ok: boolean; values?: ParameterValues }>(`/api/experiments/${experimentId}/derive`, {
        method: "POST",
        body: JSON.stringify({ parameters: initial }),
      }).then((result) => {
        if (disposed || !result.ok || !result.values) return;
        const readOnlyNames = new Set(
          schema.fields.filter((item) => item.read_only).map((item) => item.name),
        );
        setValues((old) => {
          const next = { ...old };
          for (const [name, value] of Object.entries(result.values || {})) {
            if (readOnlyNames.has(name)) next[name] = value;
          }
          return next;
        });
      }).catch(() => {
        // 派生计算失败时保持默认显示，预检会给出具体错误。
      });
    }).catch((reason) => {
      if (!disposed) setSchemaError(String(reason));
    });
    return () => { disposed = true; };
  }, [experimentId, initialDefinition]);

  useEffect(() => {
    if (!definition || definition.archived) return;
    let disposed = false;
    api<JobSummary[]>("/api/jobs").then(async (jobs) => {
      if (disposed) return;
      const recovered = recoverableJob(jobs, experimentId, requestedJobId);
      if (!recovered) return;
      try {
        const full = await api<Job>(`/api/jobs/${recovered.id}`);
        if (!disposed) setJob(full);
      } catch {
        if (!disposed) setJob({ ...recovered, events: [] });
      }
    }).catch(() => {
      // 任务列表读取失败时保持无任务状态，不影响参数编辑。
    });
    return () => { disposed = true; };
  }, [experimentId, definition]);
  useEffect(() => {
    if (fields.length) window.localStorage.setItem(layoutKey, JSON.stringify(layout));
  }, [fields.length, layout, layoutKey]);
  useEffect(() => {
    window.localStorage.setItem(collapsedKey, String(advancedCollapsed));
  }, [advancedCollapsed, collapsedKey]);

  const check = async () => {
    setActionError("");
    try {
      setPreflight(await api<PreflightResult>(`/api/experiments/${experimentId}/preflight`, {
        method: "POST",
        body: JSON.stringify({ parameters: values }),
      }));
    } catch (reason) {
      setActionError(String(reason));
    }
  };
  const saveDefaults = async () => {
    setSavingDefaults(true); setDefaultsStatus(undefined);
    try {
      const result = await api<{ ok: boolean; message: string; schema: ExperimentSchema }>(
        `/api/experiments/${experimentId}/defaults`,
        { method: "PUT", body: JSON.stringify({ parameters: values, parameter_layout: layout }) },
      );
      const savedLayout = result.schema.parameter_layout_saved
        ? validatedParameterLayout(result.schema.fields, result.schema.parameter_layout)
        : undefined;
      if (!savedLayout) throw new Error("后端未确认参数分类已保存，请重启 GUI 后端后重试");
      if (JSON.stringify(savedLayout) !== JSON.stringify(layout)) throw new Error("后端回传的参数分类与当前布局不一致，未刷新页面布局");
      setFields(result.schema.fields); setLayout(savedLayout); setSavedLayout(savedLayout);
      setDefaultsStatus({ ok: true, message: result.message });
    } catch (error) {
      setDefaultsStatus({ ok: false, message: String(error) });
    } finally { setSavingDefaults(false); }
  };
  const jobActive = Boolean(job && ["queued", "running"].includes(job.status));
  const ownActive = Boolean(job && activeJobs.some((item) => item.id === job.id));
  const blockedByOthers = hardwareBusy && !ownActive;
  const run = async () => {
    if (starting || jobActive) return;
    setStarting(true);
    setActionError("");
    try {
      const result = await api<PreflightResult>(`/api/experiments/${experimentId}/preflight`, {
        method: "POST",
        body: JSON.stringify({ parameters: values }),
      });
      setPreflight(result);
      if (result.ok) {
        setJob(await api<Job>(`/api/experiments/${experimentId}/runs`, {
          method: "POST",
          body: JSON.stringify({ parameters: values }),
        }));
      }
    } catch (reason) {
      setActionError(String(reason));
    } finally { setStarting(false); }
  };

  const updateValue = (field: SchemaField, value: ParameterValue) => {
    setValues((old) => ({ ...old, [field.name]: value }));
    if (field.name === "CONTROL_VERSION" || field.name === "CONTROL_RESULTS_ROOT") {
      // 控制版本或结果目录变化时，刷新全部派生显示值（只读触发频率与默认 Y RF 频率）。
      const next = { ...values, [field.name]: value };
      api<{ ok: boolean; values?: ParameterValues }>(`/api/experiments/${experimentId}/derive`, {
        method: "POST",
        body: JSON.stringify({ parameters: next }),
      }).then((result) => {
        if (!result.ok || !result.values) return;
        setValues((old) => ({ ...old, ...result.values }));
      }).catch(() => {
        // 派生计算失败时保持当前输入，预检会给出具体错误。
      });
    }
  };

  if (definition?.archived) return <>
    <section className="experiment-card">
      <h1>{definition.title}</h1>
      <p>此实验已归档，GUI 仅保留目录卡片，不提供运行或历史页面。</p>
      {definition.archive_path && <p>代码归档：<code>{definition.archive_path}</code></p>}
      <p>参数和历史数据仍保留。</p><Link to="/experiments">返回实验中心</Link>
    </section>
    <ExperimentViewTabs experimentId={experimentId} title={definition.title} value="target" onChange={setTab} views={["target"]} />
  </>;

  return (
    <>
      <PageHead
        eyebrow={`${definition?.category_label || "EXPERIMENT"} · ${definition?.variant || ""}`}
        title={definition?.title || "正在载入实验"}
        description={definition?.description || "读取实验定义与默认参数。"}
        experiment={definition}
      />
      <ExperimentViewTabs experimentId={experimentId} title={definition?.title} value={tab} onChange={setTab} views={["run", "target"]} />
      <div id={`${experimentId}-panel-run`} role="tabpanel" aria-labelledby={`${experimentId}-tab-run`} hidden={tab !== "run"}>
      <section className="experiment-card">
        {definition && (
          <div className="experiment-notes">
            <span>所需设备：{definition.required_devices.join(" · ")} · {definition.execution_mode === "typed_workflow" ? "新模式" : "旧模式"}</span>
          </div>
        )}
        <div className="experiment-strip">
          <div><Status>CONFIGURATION</Status><h2>实验参数</h2></div>
          <button className="secondary" disabled={savingDefaults || !fields.length} onClick={saveDefaults}>{savingDefaults ? "保存中…" : "存为默认参数"}</button>
        </div>
        {schemaError && <div className="alert error">实验参数加载失败：{schemaError}。请确认 GUI 后端已重启后刷新页面。</div>}
        <ExperimentParameterGroups fields={fields} values={values} layout={layout} setLayout={setLayout}
          advancedCollapsed={advancedCollapsed} setAdvancedCollapsed={setAdvancedCollapsed} updateValue={updateValue} />
        {blockedByOthers && <div className="alert">其他硬件任务正在运行，等待其完成后才能启动本实验。</div>}
        <div className="experiment-actions">
          <button className="secondary" disabled={starting || jobActive || !fields.length} onClick={check}>仅预检</button>
          <button disabled={starting || jobActive || !fields.length || blockedByOthers} onClick={run}>{jobActive ? "实验运行中" : starting ? "正在启动…" : "预检并运行实验"}</button>
        </div>
        {defaultsStatus && <div className={`alert ${defaultsStatus.ok ? "success" : "error"}`}>{defaultsStatus.message}</div>}
        {preflight && <div className={`alert ${preflight.ok ? "success" : "error"}`}>{preflightMessage(preflight, "参数预检通过，可以启动实验。")}</div>}
        {actionError && <div className="alert error">{actionError}</div>}
      </section>
      <JobView job={job} onUpdate={setJob} />
      </div>
    </>
  );
}
