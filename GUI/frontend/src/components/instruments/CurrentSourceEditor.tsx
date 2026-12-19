import { useEffect, useState } from "react";

import { api } from "../../api";
import type {
  ArbitraryFileInfo,
  ControlRoute,
  ControlTargetResponse,
  CurrentSourceSettings,
  CurrentSourceSnapshot,
  GS200Snapshot,
  KeithleyCalibrationInfo,
  Keithley6221Snapshot,
  Keithley6221WaveformSettings,
  KeithleyWaveformConvertResponse,
} from "../../types/api";
import { Field, SelectField } from "../FormFields";
import { Status } from "../Status";
import { errorText, formatSi } from "../units";
import { OutputSwitch, PendingChanges } from "./OutputSwitch";

type CurrentSourceEditorProps = {
  snapshot: CurrentSourceSnapshot;
  route: ControlRoute;
  onSaved: (value: ControlTargetResponse) => void;
  onError: (reason: unknown) => void;
};

type EditorCallbacks = Omit<CurrentSourceEditorProps, "snapshot">;

async function updateCurrentSource(
  route: ControlRoute,
  settings: CurrentSourceSettings,
): Promise<ControlTargetResponse> {
  return api<ControlTargetResponse>(
    `/api/control-targets/${encodeURIComponent(route.mappingKey)}/current-source`,
    {
      method: "PUT",
      body: JSON.stringify({
        device_library_revision: route.deviceLibraryRevision,
        physical_mapping_revision: route.physicalMappingRevision,
        settings,
      }),
    },
  );
}

/** 纯计算接口：6221 任意波与标定解析在 lab_workflows 中完成，前端只上传文本。 */
function convertWaveform(
  arbitraryText: string,
  calibrationText: string | null,
): Promise<KeithleyWaveformConvertResponse> {
  return api<KeithleyWaveformConvertResponse>("/api/tools/keithley-waveform-convert", {
    method: "POST",
    body: JSON.stringify({
      arbitrary_text: arbitraryText,
      calibration_text: calibrationText,
    }),
  });
}

function GS200Editor({
  snapshot,
  route,
  onSaved,
  onError,
}: EditorCallbacks & { snapshot: GS200Snapshot }) {
  const [currentMa, setCurrentMa] = useState<number | null>(snapshot.current_ma);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => setCurrentMa(snapshot.current_ma), [snapshot]);

  const save = async (settings: CurrentSourceSettings) => {
    setError("");
    setSaving(true);
    try {
      onSaved(await updateCurrentSource(route, settings));
    } catch (reason) {
      setError(errorText(reason));
      onError(reason);
    } finally {
      setSaving(false);
    }
  };

  const currentMode = snapshot.source_function.toUpperCase().startsWith("CURR");
  const text = (value: number | null) => value === null ? "未知" : formatSi(value / 1000, "A", 9);
  const changes = currentMa === snapshot.current_ma ? [] : [{ name: "电流", from: text(snapshot.current_ma), to: text(currentMa) }];
  return (
    <>
      <div className="workspace-head">
        <div>
          <Status>{snapshot.output ? "OUTPUT ON" : "OUTPUT OFF"}</Status>
          <h2>{snapshot.label}</h2>
          <p>{snapshot.idn}</p>
        </div>
      </div>
      {error && <div className="alert error">{error}</div>}
      {!currentMode && (
        <div className="alert error">
          当前设备不是电流模式。输入电流并应用后将切换到电流模式；开启输出仍需二次确认。
        </div>
      )}
      <section className="panel current-source-panel">
        <div className="panel-head">
          <div><small>MAIN MAGNETIC FIELD</small><h3>主磁场电流输出</h3></div>
        </div>
        <OutputSwitch on={snapshot.output} busy={saving} openWith={currentMa === null ? undefined : text(currentMa)}
          onSet={(output) => void save(output ? { current_ma: currentMa!, output, confirm_output_enable: true } : { output })} />
        <div className="form-grid">
          <Field
            label="电流设定值 (mA)"
            value={currentMa}
            min={snapshot.min_current_ma}
            max={snapshot.max_current_ma}
            step="any"
            disabled={saving}
            onChange={setCurrentMa}
          />
        </div>
        <details className="generator-advanced"><summary>量程与限值（只读）</summary><div className="form-grid">
          <label><span>源模式</span><input value={snapshot.source_function} disabled readOnly /></label>
          <Field label="电流量程 (mA)" value={snapshot.current_range_ma} disabled onChange={() => undefined} />
          <Field label="限压 (V)" value={snapshot.voltage_limit_v} disabled onChange={() => undefined} />
          <Field label="限流 (mA)" value={snapshot.current_limit_ma} disabled onChange={() => undefined} />
        </div></details>
        <div className="alert">
          允许范围：{snapshot.min_current_ma}～{snapshot.max_current_ma} mA。界面显示的是设备设定值，不是独立测量值。
        </div>
        <div className="panel-actions">
          <PendingChanges changes={changes} />
          <button disabled={saving || currentMa === null} onClick={() => void save({ current_ma: currentMa! })}>
            {saving ? "应用中…" : "应用并回读"}
          </button>
        </div>
      </section>
    </>
  );
}

type SourceView = "dc" | "waveform";
type DurationMode = "TIME" | "CYCLES" | "INFINITE";

function numberLabel(value: number): string {
  return value.toLocaleString(undefined, { maximumSignificantDigits: 10 });
}

function pointRange(points: number[]): [number, number] {
  let low = points[0];
  let high = points[0];
  for (const value of points) {
    if (value < low) low = value;
    if (value > high) high = value;
  }
  return [low, high];
}

function Keithley6221Editor({
  snapshot,
  route,
  onSaved,
  onError,
}: EditorCallbacks & { snapshot: Keithley6221Snapshot }) {
  const [view, setView] = useState<SourceView>("dc");
  const [currentMa, setCurrentMa] = useState(snapshot.current_ma);
  const [autorange, setAutorange] = useState(snapshot.autorange);
  const [currentRangeMa, setCurrentRangeMa] = useState(snapshot.current_range_ma);
  const [complianceV, setComplianceV] = useState(snapshot.compliance_v);
  const [analogFilter, setAnalogFilter] = useState(snapshot.analog_filter);
  const [outputResponse, setOutputResponse] = useState<"FAST" | "SLOW">(snapshot.output_response);
  const [shape, setShape] = useState(snapshot.waveform.shape);
  const [frequencyHz, setFrequencyHz] = useState(snapshot.waveform.frequency_hz);
  const [amplitudeMa, setAmplitudeMa] = useState(snapshot.waveform.amplitude_peak_ma);
  const [offsetMa, setOffsetMa] = useState(snapshot.waveform.offset_ma);
  const [dutyCycle, setDutyCycle] = useState(snapshot.waveform.duty_cycle_percent);
  const [ranging, setRanging] = useState<"BEST" | "FIXED">(snapshot.waveform.ranging);
  const initialDurationMode: DurationMode = snapshot.waveform.duration_mode === "MIXED"
    ? "TIME"
    : snapshot.waveform.duration_mode;
  const [durationMode, setDurationMode] = useState<DurationMode>(initialDurationMode);
  const [durationValue, setDurationValue] = useState(
    snapshot.waveform.duration_value
      ?? (typeof snapshot.waveform.duration_time_s === "number"
        ? snapshot.waveform.duration_time_s
        : 1),
  );
  const [arbitraryPoints, setArbitraryPoints] = useState<number[] | null>(null);
  const [arbitraryText, setArbitraryText] = useState("");
  const [arbitraryFile, setArbitraryFile] = useState("");
  const [arbitraryFileInfo, setArbitraryFileInfo] = useState<ArbitraryFileInfo | null>(null);
  const [calibration, setCalibration] = useState<KeithleyCalibrationInfo | null>(null);
  const [calibrationText, setCalibrationText] = useState<string | null>(null);
  const [calibrationFile, setCalibrationFile] = useState("");
  const [calibratedRangeMa, setCalibratedRangeMa] = useState<[number, number] | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setCurrentMa(snapshot.current_ma);
    setAutorange(snapshot.autorange);
    setCurrentRangeMa(snapshot.current_range_ma);
    setComplianceV(snapshot.compliance_v);
    setAnalogFilter(snapshot.analog_filter);
    setOutputResponse(snapshot.output_response);
    setShape(snapshot.waveform.shape);
    setFrequencyHz(snapshot.waveform.frequency_hz);
    setAmplitudeMa(snapshot.waveform.amplitude_peak_ma);
    setOffsetMa(snapshot.waveform.offset_ma);
    setDutyCycle(snapshot.waveform.duty_cycle_percent);
    setRanging(snapshot.waveform.ranging);
    setDurationMode(
      snapshot.waveform.duration_mode === "MIXED"
        ? "TIME"
        : snapshot.waveform.duration_mode,
    );
    setDurationValue(
      snapshot.waveform.duration_value
        ?? (typeof snapshot.waveform.duration_time_s === "number"
          ? snapshot.waveform.duration_time_s
          : 1),
    );
  }, [snapshot]);

  const send = async (settings: CurrentSourceSettings) => {
    setSaving(true);
    setError("");
    try {
      onSaved(await updateCurrentSource(route, settings));
    } catch (reason) {
      setError(errorText(reason));
      onError(reason);
    } finally {
      setSaving(false);
    }
  };

  const saveDc = async (output = snapshot.output) => {
    const rangeChanged = !autorange && currentRangeMa !== snapshot.current_range_ma;
    const disruptive = autorange !== snapshot.autorange
      || rangeChanged
      || outputResponse !== snapshot.output_response;
    const requiresConfirmation = output && (!snapshot.output || disruptive);
    // 打开输出已在 OutputSwitch 里确认过；输出开着时改量程或响应会中断输出，另外确认。
    if (requiresConfirmation && snapshot.output && !window.confirm(
      `改量程或输出响应会中断 Keithley 6221 输出，然后以 ${numberLabel(currentMa)} mA 重新打开。继续？`,
    )) return;

    const settings: CurrentSourceSettings = {
      current_ma: currentMa,
      output,
      confirm_output_enable: requiresConfirmation,
    };
    if (autorange !== snapshot.autorange) settings.autorange = autorange;
    if (rangeChanged) settings.current_range_ma = currentRangeMa;
    if (complianceV !== snapshot.compliance_v) settings.compliance_v = complianceV;
    if (analogFilter !== snapshot.analog_filter) settings.analog_filter = analogFilter;
    if (outputResponse !== snapshot.output_response) settings.output_response = outputResponse;
    await send(settings);
  };

  const applyConverted = (response: KeithleyWaveformConvertResponse) => {
    const converted = response.waveform;
    if (!converted) throw new Error("后端未返回波形换算结果");
    if (
      converted.minimum_ma !== null
      && converted.maximum_ma !== null
      && (
        converted.minimum_ma < snapshot.min_current_ma
        || converted.maximum_ma > snapshot.max_current_ma
      )
    ) {
      throw new Error(
        `标定换算电流 ${numberLabel(converted.minimum_ma)} ～ ${numberLabel(converted.maximum_ma)} mA `
        + `超出安全范围 ${snapshot.min_current_ma} ～ ${snapshot.max_current_ma} mA`,
      );
    }
    setArbitraryPoints(converted.points);
    setCalibratedRangeMa(
      converted.minimum_ma === null || converted.maximum_ma === null
        ? null
        : [converted.minimum_ma, converted.maximum_ma],
    );
    if (converted.amplitude_ma !== null) setAmplitudeMa(converted.amplitude_ma);
    if (converted.offset_ma !== null) setOffsetMa(converted.offset_ma);
  };

  const parseArbitraryFile = async (file: File | undefined) => {
    if (!file) return;
    setError("");
    try {
      if (!/\.(csv|txt)$/i.test(file.name)) {
        throw new Error("任意波文件必须是 .csv 或 .txt");
      }
      const text = await file.text();
      const response = await convertWaveform(text, calibrationText);
      if (!response.source) throw new Error("后端未返回任意波解析结果");
      applyConverted(response);
      setArbitraryText(text);
      setArbitraryFile(file.name);
      setArbitraryFileInfo(response.source.info);
      if (response.source.info.inferred_frequency_hz !== null) {
        setFrequencyHz(response.source.info.inferred_frequency_hz);
      }
    } catch (reason) {
      setArbitraryPoints(null);
      setArbitraryFile("");
      setArbitraryFileInfo(null);
      setCalibratedRangeMa(null);
      setError(errorText(reason));
    }
  };

  const parseCalibrationFile = async (file: File | undefined) => {
    if (!file) return;
    setError("");
    try {
      if (!/\.(yaml|yml|json)$/i.test(file.name)) {
        throw new Error("标定文件必须是 .yaml、.yml 或 .json");
      }
      const text = await file.text();
      const response = await convertWaveform(arbitraryText, text);
      const parsed = response.calibration;
      if (!parsed) throw new Error("后端未返回标定解析结果");
      if (arbitraryText) applyConverted(response);
      setCalibrationText(text);
      setCalibration(parsed);
      setCalibrationFile(file.name);
    } catch (reason) {
      setError(errorText(reason));
    }
  };

  const clearCalibration = () => {
    setCalibration(null);
    setCalibrationFile("");
    setCalibrationText(null);
    setCalibratedRangeMa(null);
    if (arbitraryText) {
      convertWaveform(arbitraryText, null).then((response) => {
        try {
          applyConverted(response);
        } catch (reason) {
          setError(errorText(reason));
        }
      }).catch((reason) => setError(errorText(reason)));
    }
  };

  const waveformEnvelope = () => {
    const [lowFactor, highFactor] = shape === "ARB" && arbitraryPoints
      ? pointRange(arbitraryPoints)
      : [-1, 1];
    return [
      offsetMa + amplitudeMa * lowFactor,
      offsetMa + amplitudeMa * highFactor,
    ];
  };

  const submitWaveform = async (
    action: Keithley6221WaveformSettings["action"],
  ) => {
    if (action === "abort") {
      await send({ waveform: { action: "abort" } });
      return;
    }
    if (shape === "ARB" && !arbitraryPoints) {
      setError("配置 ARB 前必须导入有效的任意波文件");
      return;
    }
    const [low, high] = waveformEnvelope();
    const starting = action === "configure_and_start";
    if (starting && !window.confirm(
      `确认启动 Keithley 6221 波形？\n实际电流包络：${numberLabel(low)} ～ ${numberLabel(high)} mA。`,
    )) return;

    const waveform: Keithley6221WaveformSettings = {
      action,
      shape,
      frequency_hz: frequencyHz,
      amplitude_peak_ma: amplitudeMa,
      offset_ma: offsetMa,
      duty_cycle_percent: dutyCycle,
      ranging,
      duration_mode: durationMode,
      confirm_start: starting,
    };
    if (durationMode !== "INFINITE") waveform.duration_value = durationValue;
    if (shape === "ARB" && arbitraryPoints) waveform.arbitrary_points = arbitraryPoints;
    await send({ waveform });
  };

  const [arbMin, arbMax] = arbitraryPoints
    ? pointRange(arbitraryPoints)
    : [null, null];
  return (
    <>
      <div className="workspace-head">
        <div>
          <Status>{snapshot.output ? "OUTPUT ON" : "OUTPUT OFF"}</Status>
          <h2>{snapshot.label}</h2>
          <p>{snapshot.idn}</p>
        </div>
      </div>
      {error && <div className="alert error">{error}</div>}
      <div className="mode-tabs current-source-tabs" role="tablist">
        <button className={view === "dc" ? "active" : ""} onClick={() => setView("dc")}>DC</button>
        <button className={view === "waveform" ? "active" : ""} onClick={() => setView("waveform")}>波形</button>
      </div>

      {view === "dc" ? (
        <section className="panel current-source-panel">
          <div className="panel-head">
            <div><small>DIRECT CURRENT</small><h3>直流输出</h3></div>
          </div>
          <OutputSwitch on={snapshot.output} busy={saving} openWith={`${numberLabel(currentMa)} mA`}
            onSet={(output) => void (output ? saveDc(true) : send({ output: false }))} />
          <div className="form-grid">
            <Field label="电流 (mA)" value={currentMa} min={snapshot.min_current_ma} max={snapshot.max_current_ma} step="any" disabled={saving} onChange={setCurrentMa} />
            <div className="binary-field"><span>自动量程</span><label className="switch"><input type="checkbox" checked={autorange} disabled={saving} onChange={(event) => setAutorange(event.target.checked)} /><span /></label></div>
            <Field label="固定量程 (mA)" value={currentRangeMa} min={2e-9} max={105} step="any" disabled={saving || autorange} onChange={setCurrentRangeMa} />
            <Field label="Compliance (V)" value={complianceV} min={0.1} max={105} step="any" disabled={saving} onChange={setComplianceV} />
            <div className="binary-field"><span>模拟滤波</span><label className="switch"><input type="checkbox" checked={analogFilter} disabled={saving} onChange={(event) => setAnalogFilter(event.target.checked)} /><span /></label></div>
            <SelectField label="输出响应" value={outputResponse} disabled={saving} onChange={(value) => setOutputResponse(value as "FAST" | "SLOW")}><option value="FAST">FAST</option><option value="SLOW">SLOW</option></SelectField>
          </div>
          <div className="panel-actions"><button disabled={saving} onClick={() => void saveDc()}>{saving ? "应用中…" : "应用并回读"}</button></div>
        </section>
      ) : (
        <section className="panel current-source-panel waveform-panel">
          <div className="panel-head"><div><small>INTERNAL WAVEFORM</small><h3>内部波形发生器</h3></div></div>
          <div className="form-grid">
            <SelectField label="波形" value={shape} disabled={saving} onChange={(value) => setShape(value as typeof shape)}><option value="SIN">正弦</option><option value="SQU">方波</option><option value="RAMP">Ramp</option><option value="ARB">任意波</option></SelectField>
            <Field label="峰值幅度 (mA)" value={amplitudeMa} min={2e-9} max={105} step="any" disabled={saving} onChange={setAmplitudeMa} />
            <Field label="频率 (Hz)" value={frequencyHz} min={0.001} max={100000} step="any" disabled={saving} onChange={setFrequencyHz} />
            <Field label="偏置 (mA)" value={offsetMa} min={-105} max={105} step="any" disabled={saving} onChange={setOffsetMa} />
            {shape === "SQU" && <Field label="占空比 (%)" value={dutyCycle} min={0} max={100} step="any" disabled={saving} onChange={setDutyCycle} />}
            <SelectField label="量程方式" value={ranging} disabled={saving} onChange={(value) => setRanging(value as "BEST" | "FIXED")}><option value="BEST">BEST</option><option value="FIXED">FIXED</option></SelectField>
            <SelectField label="时长" value={durationMode} disabled={saving} onChange={(value) => setDurationMode(value as DurationMode)}><option value="INFINITE">无限</option><option value="TIME">时间</option><option value="CYCLES">周期数</option></SelectField>
            {durationMode !== "INFINITE" && <Field label={durationMode === "TIME" ? "时间 (s)" : "周期数"} value={durationValue} min={durationMode === "TIME" ? 1e-7 : 0.001} max={durationMode === "TIME" ? 999999.999 : 99999999900} step="any" disabled={saving} onChange={setDurationValue} />}
          </div>
          {shape === "ARB" && (
            <div className="arb-imports">
              <div className="arb-file-row">
                <label><span>Hz 任意波文件</span><input type="file" accept=".csv,.txt,text/csv,text/plain" disabled={saving} onChange={(event) => void parseArbitraryFile(event.target.files?.[0])} /></label>
                <div className="arb-stats">
                  <strong>{arbitraryFile || "未导入"}</strong>
                  <span>点数 {arbitraryPoints?.length ?? snapshot.waveform.arbitrary_point_count}</span>
                  <span>ARB Min {arbMin === null ? "—" : numberLabel(arbMin)}</span>
                  <span>ARB Max {arbMax === null ? "—" : numberLabel(arbMax)}</span>
                  {arbitraryFileInfo && (
                    <>
                      <span>{arbitraryFileInfo.value_label}</span>
                      <span>Hz 范围 {numberLabel(arbitraryFileInfo.source_min)} ～ {numberLabel(arbitraryFileInfo.source_max)}</span>
                      <span>Hz 中心 {numberLabel(arbitraryFileInfo.normalization_center)}</span>
                      <span>Hz 半跨度 {numberLabel(arbitraryFileInfo.normalization_scale)}</span>
                      {arbitraryFileInfo.inferred_frequency_hz !== null && <span>重复频率 {numberLabel(arbitraryFileInfo.inferred_frequency_hz)} Hz</span>}
                    </>
                  )}
                </div>
              </div>
              <div className="arb-file-row">
                <label><span>6221 标定文件（可选）</span><input type="file" accept=".yaml,.yml,.json,application/yaml,application/json,text/yaml" disabled={saving} onChange={(event) => void parseCalibrationFile(event.target.files?.[0])} /></label>
                <div className="arb-stats">
                  <strong>{calibrationFile || "未使用标定，手动设置电流幅值/偏置"}</strong>
                  {calibration && (
                    <>
                      <span>Kf {numberLabel(calibration.slope_hz_per_ma)} Hz/mA</span>
                      <span>f0 {numberLabel(calibration.intercept_hz)} Hz</span>
                      <span>R² {calibration.r_squared === null ? "—" : numberLabel(calibration.r_squared)}</span>
                      {calibratedRangeMa && <span>电流 {numberLabel(calibratedRangeMa[0])} ～ {numberLabel(calibratedRangeMa[1])} mA</span>}
                      <button className="secondary compact" type="button" disabled={saving} onClick={clearCalibration}>清除标定</button>
                    </>
                  )}
                </div>
              </div>
            </div>
          )}
          <div className="panel-actions waveform-actions">
            <button className="secondary" disabled={saving} onClick={() => void submitWaveform("abort")}>停止</button>
            <button className="secondary" disabled={saving} onClick={() => void submitWaveform("configure")}>配置</button>
            <button disabled={saving} onClick={() => void submitWaveform("configure_and_start")}>{saving ? "执行中…" : "启动"}</button>
          </div>
        </section>
      )}
    </>
  );
}

export function CurrentSourceEditor(props: CurrentSourceEditorProps) {
  if (props.snapshot.type === "GS200") {
    return <GS200Editor {...props} snapshot={props.snapshot} />;
  }
  return <Keithley6221Editor {...props} snapshot={props.snapshot} />;
}
