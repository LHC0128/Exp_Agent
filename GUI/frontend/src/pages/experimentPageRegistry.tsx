import type { ReactElement } from "react";

import { ScopeCapturePage } from "./ScopeCapturePage";
import { MxYOptimalControlFrequencyPage } from "./MxYOptimalControlFrequencyPage";
import { StaticSensitivityPage } from "./StaticSensitivityPage";
import { BellBloomZCalibrationPage } from "./BellBloomZCalibrationPage";
import { NoiseSpectrumXYPage } from "./NoiseSpectrumXYPage";
import { NoiseSpectrumXYKnownNoisePage, NoiseSpectrumXYProbeAMPage } from "./NoiseSpectrumXYKnownNoisePage";
import { DetectionChainFrequencyResponsePage } from "./DetectionChainFrequencyResponsePage";
import { RFSensitivityDirectAWPage } from "./RFSensitivityDirectAWPage";
import { RFControlScaleSensitivityPage } from "./RFControlScaleSensitivityPage";
import { MxYRFFrequencyResponsePage } from "./MxYRFFrequencyResponsePage";
import { MxZOptimalControlRFSensitivityPage } from "./MxZOptimalControlRFSensitivityPage";
import { MxZFieldCalibrationPage } from "./MxZFieldCalibrationPage";

export type ExperimentPageRoute = () => ReactElement;

/**
 * 稳定实验 ID → 自定义实验页面。
 *
 * 只登记带自定义结果或历史 UI 的页面；其余稳定实验由 `ExperimentPage` 自动渲染
 * `WorkflowExperimentPage`，分析选项从 `/workflow` 清单推导（不可推导映射见
 * `components/workflow/analysisOptions.ts` 的集中表）。本表未登记的归档旧实验仍回落
 * `GenericExperimentPage` 的归档卡片。
 *
 * 同一组件服务多个稳定 ID 时按 ID 逐行登记，每行传入字面量 ID 并同时作为 `key`：
 * 切换 ID 时 React 按 key 重新挂载，页面内部状态不会沿用上一个变体。
 * 其余页面内部硬编码自己的稳定 ID，不接收任何 props。
 */
export const experimentPageRoutes: Readonly<Record<string, ExperimentPageRoute>> = {
  "mx-z-optimal-control-rf-sensitivity": () => <MxZOptimalControlRFSensitivityPage />,
  "mx-y-rf-frequency-response": () => <MxYRFFrequencyResponsePage />,
  "mx-z-field-calibration": () => <MxZFieldCalibrationPage />,
  "scope-capture": () => <ScopeCapturePage />,
  "mx-y-optimal-control-rf-frequency-response": () => <MxYOptimalControlFrequencyPage />,
  "static-sensitivity": () => <StaticSensitivityPage />,
  "bell-bloom-z-field-calibration": () => <BellBloomZCalibrationPage />,
  "noise-spectrum-xy": () => <NoiseSpectrumXYPage />,
  "noise-spectrum-xy-known-noise": () => <NoiseSpectrumXYKnownNoisePage />,
  "noise-spectrum-xy-uncontrolled-probe-am": () => <NoiseSpectrumXYProbeAMPage />,
  "detection-chain-frequency-response": () => <DetectionChainFrequencyResponsePage />,
  "rf-control-scale-sensitivity": () => <RFControlScaleSensitivityPage />,
  // 同一页面的两个稳定 ID：各自传字面量 experimentId 并作为 key，切换变体时整页重挂载。
  "rf-sensitivity-aw": () => <RFSensitivityDirectAWPage key="rf-sensitivity-aw" experimentId="rf-sensitivity-aw" />,
  "rf-sensitivity-aw-known-noise": () => <RFSensitivityDirectAWPage key="rf-sensitivity-aw-known-noise" experimentId="rf-sensitivity-aw-known-noise" />,
};
