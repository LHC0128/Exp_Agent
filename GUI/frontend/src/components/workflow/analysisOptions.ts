/** 自动页的分析选项映射与无法从清单推导的旧映射集中表。 */

export type AnalysisOptionMapping = {
  prefix: string;
  keys?: Record<string, string>;
};

export type WorkflowAnalysisFlow = {
  analysis: readonly { parameters: readonly string[] }[];
};

/**
 * 从 `/workflow` 清单推导分析选项映射：清单参数名作为外部键，前缀为空。
 * 内部选项键大写时与清单名恒等；小写时由空前缀回退转大写。
 */
export function analysisOptionsFromFlow(flow: WorkflowAnalysisFlow): AnalysisOptionMapping {
  const names = [...new Set(flow.analysis.flatMap(stage => stage.parameters))];
  return { prefix: "", keys: Object.fromEntries(names.map(name => [name, name])) };
}

export function externalAnalysisOptionKey(name: string, mapping: AnalysisOptionMapping): string {
  return mapping.keys?.[name] ?? `${mapping.prefix}${name.toUpperCase()}`;
}

/**
 * 旧薄页中无法由清单推导的映射：两页都未显式传入选项，沿用默认前缀 `ANALYSIS_`。
 * 其余旧薄页的映射均与清单推导结果一致。
 */
export const workflowAnalysisOptionOverrides: Readonly<Record<string, AnalysisOptionMapping>> = {
  "mx-rf-amplitude-sensitivity-scan": { prefix: "ANALYSIS_" },
  "pi-width-scan": { prefix: "ANALYSIS_" },
};

export type AutomaticAnalysisOptionsProps =
  | { deriveAnalysisOptions: true }
  | { analysisParameterPrefix: string; analysisParameterKeys?: Record<string, string> };

/** 自动页传给 WorkflowExperimentPage 的选项：命中集中表用表，否则按清单推导。 */
export function automaticAnalysisOptionsProps(experimentId: string): AutomaticAnalysisOptionsProps {
  const override = workflowAnalysisOptionOverrides[experimentId];
  return override
    ? { analysisParameterPrefix: override.prefix, analysisParameterKeys: override.keys }
    : { deriveAnalysisOptions: true };
}
