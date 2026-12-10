import type { ComponentProps, ComponentType } from "react";
import { WorkflowExperimentPage } from "./WorkflowExperimentPage";

type WorkflowPageOptions = Omit<ComponentProps<typeof WorkflowExperimentPage>, "experimentId">;

/**
 * 生成只配置稳定实验 ID 与选项的薄页面。
 *
 * 页头、运行/历史 Tab、流程图、分析草稿与分析操作对象选择由 WorkflowExperimentPage 统一提供；
 * 实验页面只保留自己的参数映射与结果渲染。
 */
export function workflowPage(experimentId: string, options: WorkflowPageOptions = {}): ComponentType {
  return function ExperimentPage() {
    return <WorkflowExperimentPage experimentId={experimentId} {...options} />;
  };
}
