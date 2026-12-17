/** 自动页的分析选项映射：外部键取 `/workflow` 清单的分析参数名。 */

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
