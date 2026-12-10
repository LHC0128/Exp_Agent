import type { HistoryChartMap } from "../HistoryCharts";
import { ArtifactLinks, ResultFigures, RunResultHeader, availableFigures } from "../workflow/RunResult";
import type { ParameterValues } from "../../types/api";

/** 噪声谱结果摘要的公共字段；两种实验共用。 */
type NoiseResultSummary = {
  run_id: string;
  timestamp?: string;
  completion_status: string;
  analysis_status: string;
  analysis_error?: string | null;
  parameters: ParameterValues;
  artifacts?: Record<string, string>;
  charts?: HistoryChartMap | null;
};

export type NoiseSpectrumXYSummary = NoiseResultSummary & {
  analysis_quality?: {
    psd?: { actual_rate_sa_s: number; nperseg: number; bin_width_hz: number; segments_per_point_range?: number[] | null };
    calibration?: { k: number; b: number; support_points: number; residual_std_hz: number };
    fit?: { valid_points: number; background_valid_points?: number; total_points: number; valid_frequency_extent_hz: number[] | null };
    warnings?: string[];
  };
};

export type NoiseInjectionSummary = NoiseResultSummary & {
  analysis_quality?: {
    dispersion?: Record<string, unknown>;
    status?: string;
    psd?: { actual_rate_sa_s: number; nperseg: number; bin_width_hz: number; paired_points?: number };
    calibration?: { k: number; b: number; support_points: number; residual_std_hz?: number; source?: string };
    comparison?: {
      valid_points: number; total_points: number; median_ratio: number | null;
      criteria_pass: boolean; negative_differential_points?: number;
      pass_low?: number; pass_high?: number;
      signed_differences_retained?: boolean;
      in_band_valid_points?: number; in_band_total_points?: number;
      in_band_background?: { median_ratio: number | null; resolved_points: number; total_points: number };
      out_of_band_background?: { median_ratio: number | null; resolved_points: number; total_points: number };
    };
    truth_chain?: { K_Z_Hz_per_V: number; dispersion_slope_v_per_hz: number };
    warnings?: string[];
    fit_quality?: {
      valid_background_bins: number; total_bins: number;
      negative_delta_bins: number; positive_delta_bins: number;
      valid_controlled_bins?: number;
      negative_controlled_delta_bins?: number;
      positive_controlled_delta_bins?: number;
      background_method_on?: Record<string, number>;
      background_method_off?: Record<string, number>;
    };
  };
};

const XY_FIGURE_LABELS: Record<string, string> = {
  "calibration.png": "PSD 脊线与正弦峰值标定",
  "noise_spectrum_2d.png": "二维噪声谱（未标定时纵轴为扫描电压）",
  "noise_spectrum_lines.png": "典型控制点噪声谱",
  "noise_spectra_extracted.png": "提取的可控与不可控噪声谱",
  "diagonal_analysis.png": "PSD 斜线特征诊断",
  "psd_column_diagnostics.png": "PSD 逐列拟合诊断",
  "fit_quality.png": "拟合残差、留出误差与线宽",
  "background_identifiability.png": "不可控背景的模型拟合与远端平台来源",
};
const XY_DOWNLOADS = [
  "noise_spectra.npz",
  "noise_spectra.csv",
  "calibration.npz",
  "popt_fit.npz",
  "psd_matrix.npz",
  "analysis_summary.json",
  "fit_diagnostics.npz",
  "global_comparison.npz",
];
const INJECTION_FIGURE_LABELS: Record<string, string> = {
  "known_noise_preview.png": "任意波、目标谱与波形计算谱",
  "differential_psd.png": "差分 PSD 热图与脊线",
  "noise_spectrum_2d.png": "平均 PSD 二维谱",
  "noise_spectra_extracted.png": "差分响应系数",
  "lorentzian_line_shapes.png": "若干频率列的洛伦兹线形与拟合",
  "controlled_uncontrolled_comparison.png": "受控响应与不可控背景的注入前后对比",
  "signed_spectral_difference.png": "受控响应与不可控背景的基线和有符号差谱（双 Y 轴）",
  "measured_vs_truth.png": "测得谱与真值谱对比",
  "dispersion_scan.png": "色散线形与线形拟合",
};
const INJECTION_DOWNLOADS = [
  "known_noise_preview.npz",
  "noise_spectra.npz",
  "noise_spectra.csv",
  "calibration.npz",
  "popt_fit.npz",
  "separated_spectra.npz",
  "dispersion_source.npz",
  "dispersion_source.json",
  "psd_matrices.npz",
  "analysis_summary.json",
  "fit_diagnostics.npz",
];

/** 数值格式化：null/非有限值显示为破折号。 */
export const formatNoise = (value: number | null | undefined, digits = 3) =>
  value == null || !Number.isFinite(value) ? "—" : value.toFixed(digits);

/** 结果图与产物下载：按图题表渲染存在的图，交互图已替换的静态图不再重复显示。 */
function ResultArtifacts({ value, figureLabels, downloads }: {
  value: NoiseResultSummary;
  figureLabels: Record<string, string>;
  downloads: readonly string[];
}) {
  const artifacts = value.artifacts ?? {};
  const figures = Object.entries(figureLabels);
  return <>
    {!availableFigures(artifacts, figures, value.charts).length && !Object.keys(value.charts ?? {}).length
      && <p className="zaw-empty">本次运行暂无结果图。</p>}
    <ResultFigures artifacts={artifacts} figures={figures} charts={value.charts} eagerFirst />
    {downloads.some((name) => artifacts[name]) && <ArtifactLinks artifacts={artifacts} names={downloads} />}
  </>;
}

/** 二维噪声谱实验的结果卡片。 */
export function NoiseSpectrumXYResult({ value }: { value: NoiseSpectrumXYSummary }) {
  const quality = value.analysis_quality;
  return <div className="zaw-latest">
    <RunResultHeader runId={value.run_id} timestamp={value.timestamp}
      completionStatus={value.completion_status} analysisStatus={value.analysis_status} />
    {value.analysis_error && <div className="alert error">{value.analysis_error}</div>}
    {quality?.psd && <p>
      实际 Welch 每段点数：{quality.psd.nperseg}；
      频率格间距：{quality.psd.bin_width_hz.toFixed(3)} Hz；
      实际采样率：{quality.psd.actual_rate_sa_s.toFixed(3)} Sa/s；
      每点平均段数：{quality.psd.segments_per_point_range?.join("–") ?? "未记录"}。
    </p>}
    {quality?.calibration && <p>
      移动峰标定 K = {quality.calibration.k.toFixed(1)} Hz/V；
      支持 {quality.calibration.support_points} 个控制点；
      残差标准差 {quality.calibration.residual_std_hz.toFixed(1)} Hz。
    </p>}
    {quality?.fit && <p>
      通过质量验收 {quality.fit.valid_points} / {quality.fit.total_points} 个频率点；
      {quality.fit.background_valid_points !== undefined && <>不可控背景独立有效 {quality.fit.background_valid_points} 点；</>}
      无效点保留为空，不插值或外推。
    </p>}
    {quality?.warnings?.map((warning) => <p key={warning}>{warning}</p>)}
    <ResultArtifacts value={value} figureLabels={XY_FIGURE_LABELS} downloads={XY_DOWNLOADS} />
  </div>;
}

/** 已知噪声注入 / 不可控 Probe AM 噪声实验的结果卡片。 */
export function NoiseSpectrumInjectionResult({ value, probeAm }: {
  value: NoiseInjectionSummary;
  probeAm: boolean;
}) {
  const quality = value.analysis_quality;
  const comparison = quality?.comparison;
  return <div className="zaw-latest">
    <RunResultHeader runId={value.run_id} timestamp={value.timestamp}
      completionStatus={value.completion_status} analysisStatus={value.analysis_status} />
    {probeAm && <p>Z 已知可控噪声：{value.parameters.INJECT_CONTROLLED_NOISE ? "持续注入" : "未注入"}</p>}
    {quality?.dispersion && <details><summary>标定来源与条件差异</summary><pre>{JSON.stringify(quality.dispersion, null, 2)}</pre></details>}
    {value.analysis_error && <div className="alert error">{value.analysis_error}</div>}
    {comparison && <>
      <p>
        判据{comparison.criteria_pass ? "通过" : "未通过"}：带内中位比值 {formatNoise(comparison.median_ratio)}；
        有效 {comparison.valid_points} / {comparison.total_points} 个频率点
        （非正差分 {comparison.negative_differential_points ?? 0} 个
        {comparison.signed_differences_retained ? "已保留" : "已剔除"}）。
      </p>
      {comparison.in_band_total_points !== undefined && <p>
        注入带内有效 {comparison.in_band_valid_points} / {comparison.in_band_total_points} 点；
        覆盖不足 50% 时判据不通过。
      </p>}
      {(["in_band_background", "out_of_band_background"] as const).map((key) => {
        const background = comparison[key];
        return background && <p key={key}>
          {key === "in_band_background" ? "带内" : "带外"}背景 ON/OFF 中位比值：{formatNoise(background.median_ratio)}；
          可辨识 {background.resolved_points} / {background.total_points} 点。
        </p>;
      })}
      {comparison.pass_low !== undefined && comparison.pass_high !== undefined && (
        <p>阈值区间：[{formatNoise(comparison.pass_low)}, {formatNoise(comparison.pass_high)}]。</p>
      )}
    </>}
    {probeAm && quality?.fit_quality && <p>
      ΔN_S1 有效频点 {quality.fit_quality.valid_background_bins} / {quality.fit_quality.total_bins}；
      负差 {quality.fit_quality.negative_delta_bins} 点保留，正差 {quality.fit_quality.positive_delta_bins} 点。
      {quality.fit_quality.valid_controlled_bins !== undefined && <>受控响应 ΔS_beta 有效频点 {quality.fit_quality.valid_controlled_bins}；
        负差 {quality.fit_quality.negative_controlled_delta_bins} 点，正差 {quality.fit_quality.positive_controlled_delta_bins} 点。</>}
      N_S1 为锁相测量端 PSD，S_beta 为拟合受控响应系数；均未标定为 Probe 光功率谱。
      {quality.fit_quality.background_method_on && <>
        不可控背景独立验收；远端平台补充 ON {quality.fit_quality.background_method_on.off_resonance_plateau ?? 0} 点、
        OFF {quality.fit_quality.background_method_off?.off_resonance_plateau ?? 0} 点，可控响应只展示各态通过的部分。
      </>}
    </p>}
    {quality?.truth_chain && <p>
      真值链 K_Z = {formatNoise(quality.truth_chain.K_Z_Hz_per_V, 1)} Hz/V；
      色散斜率 = {formatNoise(quality.truth_chain.dispersion_slope_v_per_hz, 6)} V/Hz。
    </p>}
    {quality?.calibration && (quality.calibration.source === "configured_K_B"
      ? <p>暂定控制轴 K = {formatNoise(quality.calibration.k, 1)} Hz/V，B = {formatNoise(quality.calibration.b, 1)} Hz；峰位来自运行参数，仅供暂时分析。</p>
      : <p>
        移动峰标定 K = {formatNoise(quality.calibration.k, 1)} Hz/V；
        支持 {quality.calibration.support_points} 个控制点。
      </p>)}
    {quality?.warnings?.map((warning) => <p key={warning}>{warning}</p>)}
    <ResultArtifacts value={value} figureLabels={INJECTION_FIGURE_LABELS} downloads={INJECTION_DOWNLOADS} />
  </div>;
}
