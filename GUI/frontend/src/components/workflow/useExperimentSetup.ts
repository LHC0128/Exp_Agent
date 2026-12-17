import { useEffect, useRef, useState } from "react";
import { api } from "../../api";
import { recoverableJob, useRequestedJobId } from "../experimentNavigation";
import { defaultParameterLayout, validatedParameterLayout } from "./parameterLayout";
import type {
  ExperimentDefinition, ExperimentSchema, Job, JobSummary, ParameterLayout, ParameterValues,
} from "../../types/api";

const identityParameters = (values: ParameterValues) => values;

/** 页面刷新后要恢复的进行中任务；`kind` 区分分析/对比任务。 */
export type RecoveryTarget = { kind?: "analysis" | "comparison"; apply: (job: Job) => void };

/**
 * 实验页公共初始化：读取实验定义、字段、默认参数与参数布局，并恢复页面刷新前进行中的任务。
 *
 * 定义/字段/布局只在实验 ID 变化时重新读取；恢复回调经 ref 读取，调用方不必保持引用稳定。
 */
export function useExperimentSetup({ experimentId, initialDefinition, normalizeParameters = identityParameters, recover = [],
  alwaysUseParameterLayout = false, setError }: {
  experimentId: string;
  /** 路由层已读取的实验定义；传入后不重复请求定义接口。 */
  initialDefinition?: ExperimentDefinition;
  /** 启动前对默认参数做的整表变换，如共同触发参数归一化。 */
  normalizeParameters?: (values: ParameterValues) => ParameterValues;
  /** 按顺序恢复的任务；每个目标只恢复第一条匹配记录。 */
  recover?: RecoveryTarget[];
  /** 是否无条件采用后端返回的参数布局（RFSensitivityDirectAW 页面历史上不看 parameter_layout_saved）。 */
  alwaysUseParameterLayout?: boolean;
  setError: (message: string) => void;
}) {
  const BASE = `/api/experiments/${experimentId}`;
  const requestedJobId = useRequestedJobId();
  const recovery = useRef(recover);
  recovery.current = recover;
  const [definition, setDefinition] = useState<ExperimentDefinition | undefined>(initialDefinition);
  const [fields, setFields] = useState<ExperimentSchema["fields"]>([]);
  const [values, setValues] = useState<ParameterValues>({});
  const [layout, setLayout] = useState<ParameterLayout>({ basic: [], advanced: [] });
  const [savedLayout, setSavedLayout] = useState<ParameterLayout>({ basic: [], advanced: [] });

  useEffect(() => {
    let disposed = false;
    const definitionRequest = initialDefinition
      ? Promise.resolve(initialDefinition)
      : api<ExperimentDefinition>(BASE);
    void Promise.all([
      definitionRequest, api<ExperimentSchema>(`${BASE}/schema`), api<JobSummary[]>("/api/jobs"),
    ]).then(async ([def, schema, jobs]) => {
      if (disposed) return;
      setDefinition(def); setFields(schema.fields);
      setValues(normalizeParameters(Object.fromEntries(schema.fields.map(field => [field.name, field.default]))));
      const saved = alwaysUseParameterLayout || schema.parameter_layout_saved
        ? validatedParameterLayout(schema.fields, schema.parameter_layout) : undefined;
      const initial = saved ?? defaultParameterLayout(schema.fields);
      setLayout(initial); setSavedLayout(initial);
      for (const target of recovery.current) {
        const recovered = recoverableJob(jobs, experimentId, requestedJobId, target.kind);
        if (!recovered) continue;
        const full = await api<Job>(`/api/jobs/${recovered.id}`);
        if (disposed) return;
        target.apply(full);
      }
    }).catch(reason => { if (!disposed) setError(String(reason)); });
    return () => { disposed = true; };
  }, [BASE, experimentId, initialDefinition, normalizeParameters, alwaysUseParameterLayout, setError, requestedJobId]);

  return { definition, setDefinition, fields, setFields, values, setValues, layout, setLayout, savedLayout, setSavedLayout, requestedJobId };
}
