import { historyParameterValues } from "./experimentHelpers";
import { ScopePlot } from "../components/ScopePlot";
import { NoiseSpectrumInjectionResult, formatNoise } from "../components/NoiseSpectrumXY/ResultPanels";
import {
  WorkflowExperimentPage, type RenderPreviewContext,
} from "./WorkflowExperimentPage";
import type { ParameterValues } from "../types/api";

const KNOWN_NOISE_ID = "noise-spectrum-xy-known-noise";
const PROBE_AM_ID = "noise-spectrum-xy-uncontrolled-probe-am";
const ANALYSIS_KEYS = { ratio_pass_low: "RATIO_PASS_LOW", ratio_pass_high: "RATIO_PASS_HIGH" };

type WaveformPreview = {
  error?: string;
  nperseg?: number;
  bin_width_hz?: number;
  segments_per_point?: number;
  scan_seconds?: number;
  sample_rate_sa_s?: number;
  line_spacing_hz?: number;
  nyquist_hz?: number;
  design_peak_v?: number;
  aligned_amplitude_vpp?: number;
  aligned_amplitude_safe?: boolean;
  realized_psd_scale?: number;
  z_aligned_amplitude_vpp?: number;
  z_aligned_amplitude_safe?: boolean;
  z_realized_psd_scale?: number;
  actual_waveform_peak_v?: number;
  waveform_rms_v?: number;
  equivalent_noise_hz_per_rt_hz?: number;
  z_calibration_k_hz_per_v?: number;
  waveform_time_s?: number[];
  waveform_voltage_v?: number[];
  spectrum_frequency_hz?: number[];
  target_psd_v2_per_hz?: number[];
  calculated_psd_v2_per_hz?: number[];
};

export function NoiseSpectrumXYKnownNoisePage() {
  return <NoiseSpectrumXYInjectionPage experimentId={KNOWN_NOISE_ID} probeAm={false} />;
}

export function NoiseSpectrumXYProbeAMPage() {
  return <NoiseSpectrumXYInjectionPage experimentId={PROBE_AM_ID} probeAm />;
}

function WaveformPreview({ ctx, probeAm }: { ctx: RenderPreviewContext; probeAm: boolean }) {
  const preview = ctx.derived as unknown as WaveformPreview;
  const values = ctx.values;
  return (
    <div aria-label="噪声波形与分段预览" aria-live="polite">
      <h3>噪声波形与分段预览（只读）</h3>
      {ctx.derivedError
        // 模板以“派生预览失败”前缀上报，本页沿用原错误文案。
        ? <p className="alert error">{ctx.derivedError.replace("派生预览失败", "无法计算波形与分段预览")}</p>
        : <>
          <p>波形：采样率 {formatNoise(preview.sample_rate_sa_s, 0)} Sa/s；谱线间隔 {formatNoise(preview.line_spacing_hz, 1)} Hz；
            Nyquist {formatNoise((preview.nyquist_hz ?? Number.NaN) / 1000, 1)} kHz。</p>
          <p>设计峰值 {formatNoise(preview.design_peak_v)} V；实际注入谱 = 设计谱 × {formatNoise(preview.realized_psd_scale)}；
            波形 RMS {formatNoise(preview.waveform_rms_v)} V。</p>
          <p>
            达到设计谱密度需设注入幅度 {formatNoise(preview.aligned_amplitude_vpp)} Vpp。
            <button
              className="secondary"
              disabled={ctx.busy || preview.aligned_amplitude_vpp === undefined
                || (probeAm && !preview.aligned_amplitude_safe)
                || Math.abs((Number(values.NOISE_AMPLITUDE_VPP) || 0)
                  - (preview.aligned_amplitude_vpp ?? Number.NaN)) < 1e-6}
              onClick={() => ctx.setValues((current) => ({
                ...current,
                NOISE_AMPLITUDE_VPP: preview.aligned_amplitude_vpp ?? current.NOISE_AMPLITUDE_VPP,
              }))}
            >{probeAm ? "对齐 Probe AM 幅度" : "对齐注入幅度"}</button>
            {probeAm && preview.aligned_amplitude_vpp !== undefined && !preview.aligned_amplitude_safe
              && <span role="status"> 对齐幅度超出 Probe AOM AM 安全限值，请手动选择安全幅度。</span>}
          </p>
          {!probeAm && <p>等效频率噪声（带内中位）{formatNoise(preview.equivalent_noise_hz_per_rt_hz)} Hz/√Hz
            （手动 K_Z = {formatNoise(preview.z_calibration_k_hz_per_v, 1)} Hz/V）。</p>
          }
          {probeAm && <p>AM 输入峰值 ±{formatNoise((Number(values.NOISE_AMPLITUDE_VPP) || 0) / 2)} V；设计谱为参考值，分析同时保存实际任意波 Welch PSD。</p>}
          {probeAm && <p>Z 可控噪声{values.INJECT_CONTROLLED_NOISE ? "将持续注入" : "本次不注入"}；
            开启时电压谱 = 设计谱 × {formatNoise(preview.z_realized_psd_scale)}；
            达到设计谱密度需设幅度 {formatNoise(preview.z_aligned_amplitude_vpp)} Vpp。
            <button
              className="secondary"
              disabled={ctx.busy || preview.z_aligned_amplitude_vpp === undefined
                || !preview.z_aligned_amplitude_safe
                || Math.abs((Number(values.Z_NOISE_AMPLITUDE_VPP) || 0)
                  - (preview.z_aligned_amplitude_vpp ?? Number.NaN)) < 1e-6}
              onClick={() => ctx.setValues((current) => ({
                ...current,
                Z_NOISE_AMPLITUDE_VPP: preview.z_aligned_amplitude_vpp ?? current.Z_NOISE_AMPLITUDE_VPP,
              }))}
            >对齐 Z 噪声幅度</button>
            {preview.z_aligned_amplitude_vpp !== undefined && !preview.z_aligned_amplitude_safe
              && <span role="status"> 对齐幅度超出 Z 通道安全限值，请手动选择安全幅度。</span>}
          </p>}
          <p>Welch：每段点数 {preview.nperseg ?? "—"}；每点平均段数 {preview.segments_per_point ?? "—"}；
            格间距 {formatNoise(preview.bin_width_hz)} Hz。</p>
          <p>扫描采集与等待约 {formatNoise(preview.scan_seconds, 1)} 秒（每点两段，相邻点交替 OFF→ON / ON→OFF，两态均等待稳定）。</p>
          {preview.waveform_time_s?.length && preview.waveform_voltage_v?.length ? <>
            <h4>任意波时域</h4>
            <div className="known-noise-chart">
              <ScopePlot
                mode="time"
                reset={0}
                traces={[{ id: "Injected arbitrary waveform", x: preview.waveform_time_s, y: preview.waveform_voltage_v }]}
              />
            </div>
          </> : null}
          {preview.spectrum_frequency_hz?.length && preview.target_psd_v2_per_hz?.length && preview.calculated_psd_v2_per_hz?.length ? <>
            <h4>{probeAm ? "设计谱参考与波形计算谱" : "目标谱与波形计算谱"}</h4>
            <div className="known-noise-chart">
              <ScopePlot
                mode="frequency"
                xScale="log"
                yScale="log"
                reset={0}
                traces={[
                  { id: "Target PSD", x: preview.spectrum_frequency_hz, y: preview.target_psd_v2_per_hz },
                  { id: "Welch PSD from waveform", x: preview.spectrum_frequency_hz, y: preview.calculated_psd_v2_per_hz },
                ]}
              />
            </div>
          </> : null}
        </>}
      <p>预览基于请求采样率与设计谱；实际值以分析结果为准。三个谱段数组必须等长，逗号分隔。</p>
    </div>
  );
}

function NoiseSpectrumXYInjectionPage({ experimentId, probeAm }: { experimentId: string; probeAm: boolean }) {
  return <WorkflowExperimentPage
    experimentId={experimentId}
    analysisParameterKeys={probeAm ? undefined : ANALYSIS_KEYS}
    eyebrow={probeAm ? "MEASUREMENT · PROBE AM NOISE" : "VERIFICATION · KNOWN INJECTION"}
    startLabel={probeAm ? undefined : "完整运行"}
    fillBack={({ summary, fields }) => {
      const compatible: ParameterValues = historyParameterValues(fields, summary.parameters);
      if (probeAm && !Object.hasOwn(summary.parameters, "INJECT_CONTROLLED_NOISE")) {
        compatible.INJECT_CONTROLLED_NOISE = false;
      }
      if (!probeAm && !Object.hasOwn(summary.parameters, "Z_CALIBRATION_K_HZ_PER_V")) {
        compatible.Z_CALIBRATION_K_HZ_PER_V = 0;
      }
      return { values: compatible };
    }}
    renderResult={value => <NoiseSpectrumInjectionResult value={value} probeAm={probeAm} />}
    renderPreview={ctx => (
      <details className="xy-workflow-preview">
        <summary>{probeAm ? "AM 噪声波形、可选 Z 注入与 Welch 预览" : "波形、注入真值与 Welch 预览"}</summary>
        <WaveformPreview ctx={ctx} probeAm={probeAm} />
      </details>
    )}
  />;
}
