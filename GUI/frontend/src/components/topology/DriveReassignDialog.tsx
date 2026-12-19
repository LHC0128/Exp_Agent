import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";

import { api, type ApiError } from "../../api";
import type { components } from "../../types/openapi";

import "./driveReassign.css";

export type DriveReassignDialogProps = {
  quantity: components["schemas"]["TopologyQuantity"];
  onClose: () => void;
  /** 保存成功后由调用方重新读取装置拓扑。 */
  onSaved: () => void;
};

// 以下类型与 lab_workflows/drive_reassign.py 的同名模型一致；openapi.d.ts 重新生成后换成 components["schemas"] 里的同名类型。
export type DriveEndpoint = { kind: "channel" | "signal_output"; index: number };
export type DrivePortOption = {
  device_id: string; device_label: string; short_text: string; endpoint: DriveEndpoint;
  capabilities?: string[]; occupied_by?: { key: string; label: string }[]; current?: boolean;
};
export type DriveLoopOption = {
  id: string; label: string; series?: { name: string; ohm?: number | null }[]; series_ohm?: number | null; current?: boolean;
};
export type DriveOptions = {
  key: string; label: string;
  current: { device_id: string; short_text: string; endpoint: DriveEndpoint; coils?: string[]; loop?: string | null };
  ports?: DrivePortOption[]; coils?: { id: string; label: string; current?: boolean }[]; loops?: DriveLoopOption[];
  capability_labels?: Record<string, string>;
  mapping_revision: string; wiring_revision: string; coils_revision: string;
};
export type DriveChange = {
  device_id: string; endpoint: DriveEndpoint; coil?: string | null; loop?: string | null;
  new_loop?: { label: string; series?: { name: string; ohm?: number | null }[]; note: string } | null;
  mapping_revision: string; wiring_revision: string; coils_revision: string;
};
export type DriveExperiment = { id: string; title: string };
export type DriveChangePreview = {
  errors?: string[]; warnings?: string[]; changes?: string[]; unplug?: string[]; plug?: string[];
  experiments_gain?: DriveExperiment[]; experiments_lose?: DriveExperiment[];
};

const NEW_LOOP = "__new__";
const PREVIEW_DELAY_MS = 250;

type SeriesRow = { name: string; ohm: string };
type Form = { port: string; coil: string; loop: string; label: string; note: string; series: SeriesRow[] };
/** 一次预览请求的结果；``body`` 是对应的请求体，与当前表单不同即过时。 */
type PreviewResult = { body: string; data?: DriveChangePreview; error?: ApiError };

const portKey = (deviceId: string, endpoint: DriveEndpoint) => `${deviceId}|${endpoint.kind}|${endpoint.index}`;
const currentPort = (options: DriveOptions) => portKey(options.current.device_id, options.current.endpoint);
/** 已确认的线圈；只有候选或没标线圈时为空。 */
const currentCoil = (options: DriveOptions) => options.current.coils?.length === 1 ? options.current.coils[0] : "";

const initialForm = (options: DriveOptions): Form => ({
  port: currentPort(options), coil: currentCoil(options), loop: options.current.loop ?? "",
  label: "", note: "", series: [{ name: "串联电阻", ohm: "" }],
});

/** 表单对应的请求体；内容不全或没有改动时给出提示文字。 */
function driveChangeFrom(options: DriveOptions, form: Form): { change: DriveChange } | { hint: string } {
  const port = options.ports?.find(item => portKey(item.device_id, item.endpoint) === form.port);
  if (!port) return { hint: "请选择驱动端口。" };
  if (form.port === currentPort(options) && form.coil === currentCoil(options) && form.loop === (options.current.loop ?? "")) {
    return { hint: "选择新的端口、线圈或回路后，这里列出改动与拔插清单。" };
  }
  const hasCoils = Boolean(options.coils?.length);
  if (hasCoils && !form.coil) return { hint: "请选定所接的线圈。" };
  let newLoop: DriveChange["new_loop"] = null;
  if (form.loop === NEW_LOOP) {
    if (!form.label.trim() || !form.note.trim()) return { hint: "请填写新回路的名称与来源说明。" };
    if (form.series.some(row => !row.name.trim())) return { hint: "请给每个串联元件写名称，不用的行请删除。" };
    const values = form.series.map(row => row.ohm.trim() === "" ? null : Number(row.ohm));
    if (values.some(value => value !== null && (!Number.isFinite(value) || value < 0))) {
      return { hint: "阻值请填非负数字（单位 Ω），不知道时留空。" };
    }
    newLoop = {
      label: form.label.trim(), note: form.note.trim(),
      series: form.series.map((row, index) => ({ name: row.name.trim(), ohm: values[index] })),
    };
  }
  return {
    change: {
      device_id: port.device_id, endpoint: port.endpoint,
      coil: hasCoils ? form.coil : null, loop: newLoop || !form.loop ? null : form.loop, new_loop: newLoop,
      mapping_revision: options.mapping_revision, wiring_revision: options.wiring_revision, coils_revision: options.coils_revision,
    },
  };
}

function loopText(loop: DriveLoopOption) {
  if (!loop.series?.length) return `${loop.label}（无串联元件）`;
  return `${loop.label}（${loop.series_ohm === null || loop.series_ohm === undefined ? "串联阻值未知" : `串联 ${loop.series_ohm} Ω`}）`;
}

function TextList({ title, items, tone = "" }: { title: string; items?: string[]; tone?: string }) {
  if (!items?.length) return null;
  return <section className={`dr-block ${tone}`}><h3>{title}</h3><ul>{items.map(item => <li key={item}>{item}</li>)}</ul></section>;
}

/** 拆、接两列清单；两列都空时说明接线记录不变。 */
function CableList({ preview }: { preview: DriveChangePreview }) {
  if (!preview.unplug?.length && !preview.plug?.length) return <p className="dr-hint">接线记录里没有要拆或要接的线。</p>;
  return (
    <div className="dr-cables">
      <TextList title="要拆的线" items={preview.unplug} tone="unplug" />
      <TextList title="要接的线" items={preview.plug} tone="plug" />
    </div>
  );
}

function Experiments({ title, items, tone }: { title: string; items?: DriveExperiment[]; tone: string }) {
  if (!items?.length) return null;
  return (
    <section className={`dr-block ${tone}`}>
      <h3>{title}（{items.length}）</h3>
      <ul className="dr-exps">{items.map(item => <li key={item.id} title={item.id}>{item.title}</li>)}</ul>
    </section>
  );
}

function PreviewPanel({ preview }: { preview: DriveChangePreview }) {
  if (preview.errors?.length) {
    return (
      <div className="alert error" role="alert">
        <b>不能这样换：</b>
        <ul>{preview.errors.map(item => <li key={item}>{item}</li>)}</ul>
      </div>
    );
  }
  return (
    <>
      <TextList title="将写入的改动" items={preview.changes} />
      <CableList preview={preview} />
      <TextList title="请核对" items={preview.warnings} tone="warn" />
      <Experiments title="换过去后不再满足的实验" items={preview.experiments_lose} tone="bad" />
      <Experiments title="换过去后新满足的实验" items={preview.experiments_gain} tone="ok" />
    </>
  );
}

type FieldsProps = { form: Form; update: (change: Partial<Form>) => void };

function NewLoopFields({ form, update }: FieldsProps) {
  const setRow = (index: number, change: Partial<SeriesRow>) =>
    update({ series: form.series.map((row, at) => at === index ? { ...row, ...change } : row) });
  return (
    <fieldset className="dr-loop">
      <legend>新回路</legend>
      <label><span>回路名称</span>
        <input value={form.label} placeholder="例如 Y 通道 DG 驱动（50 Ω）" onChange={event => update({ label: event.target.value })} />
      </label>
      <div className="dr-series">
        <span>串联元件</span>
        {form.series.map((row, index) => (
          <div key={index}>
            <input aria-label={`元件 ${index + 1} 名称`} value={row.name} onChange={event => setRow(index, { name: event.target.value })} />
            <input aria-label={`元件 ${index + 1} 阻值（Ω）`} inputMode="decimal" placeholder="阻值 Ω，未知留空" value={row.ohm}
              onChange={event => setRow(index, { ohm: event.target.value })} />
            <button type="button" className="secondary" aria-label={`删除元件 ${index + 1}`}
              onClick={() => update({ series: form.series.filter((_, at) => at !== index) })}>删除</button>
          </div>
        ))}
        <button type="button" className="secondary" onClick={() => update({ series: [...form.series, { name: "", ohm: "" }] })}>添加元件</button>
      </div>
      <label><span>来源说明</span>
        <textarea rows={2} value={form.note} placeholder="谁在什么时候换的、阻值怎么得来的" onChange={event => update({ note: event.target.value })} />
      </label>
    </fieldset>
  );
}

function DriveFields({ options, form, update }: FieldsProps & { options: DriveOptions }) {
  const id = useId();
  const ports = options.ports ?? [];
  const coils = options.coils ?? [];
  const confirmed = currentCoil(options);
  const devices = [...new Map(ports.map(item => [item.device_id, item.device_label]))];
  const capabilities = ports.find(item => portKey(item.device_id, item.endpoint) === form.port)?.capabilities ?? [];
  return (
    <div className="dr-fields">
      <label><span id={`${id}-port`}>驱动端口</span>
        <select aria-labelledby={`${id}-port`} value={form.port} onChange={event => update({ port: event.target.value })}>
          {devices.map(([deviceId, label]) => (
            <optgroup key={deviceId} label={label}>
              {ports.filter(item => item.device_id === deviceId).map(item => {
                const value = portKey(item.device_id, item.endpoint);
                const occupied = item.occupied_by?.length ? `（已被 ${item.occupied_by.map(user => user.label).join("、")} 占用）` : "";
                return (
                  <option key={value} value={value} disabled={!item.current && Boolean(occupied)}>
                    {`${item.short_text}${item.current ? "（当前）" : occupied}`}
                  </option>
                );
              })}
            </optgroup>
          ))}
        </select>
        <small>{capabilities.length
          ? `可输出：${capabilities.map(name => options.capability_labels?.[name] ?? name).join("、")}`
          : "驱动层不支持用该端口驱动物理量，需要它的实验不能运行。"}</small>
      </label>
      {coils.length > 0 && <>
        <label><span>所接线圈</span>
          <select value={form.coil} onChange={event => update({ coil: event.target.value })}>
            {!confirmed && <option value="">请选定（当前只有候选）</option>}
            {coils.map(item => <option key={item.id} value={item.id}>{`${item.label}${item.current ? confirmed ? "（当前）" : "（候选）" : ""}`}</option>)}
          </select>
        </label>
        <label><span>回路</span>
          <select value={form.loop} onChange={event => update({ loop: event.target.value })}>
            <option value="">不标回路</option>
            {(options.loops ?? []).map(item => <option key={item.id} value={item.id}>{`${loopText(item)}${item.current ? "（当前）" : ""}`}</option>)}
            <option value={NEW_LOOP}>登记新回路…</option>
          </select>
        </label>
        {form.loop === NEW_LOOP && <NewLoopFields form={form} update={update} />}
      </>}
    </div>
  );
}

/** 「换端口」对话框：选新的驱动端口、线圈与回路，预览改动后一起更新映射、接线记录与线圈台账；不控制仪器。 */
export function DriveReassignDialog({ quantity, onClose, onSaved }: DriveReassignDialogProps) {
  const path = `/api/setup-topology/drives/${encodeURIComponent(quantity.key)}`;
  const titleId = useId();
  const dialog = useRef<HTMLDivElement>(null);
  const [options, setOptions] = useState<DriveOptions>();
  const [form, setForm] = useState<Form>();
  const [loadError, setLoadError] = useState<ApiError>();
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<PreviewResult>();
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<ApiError>();
  const [saved, setSaved] = useState<DriveChangePreview>();

  useEffect(() => {
    const previous = document.activeElement;
    dialog.current?.focus();
    return () => { if (previous instanceof HTMLElement) previous.focus(); };
  }, []);

  // attempt 递增即重新读取；已填的内容保留，只换可选项与修订号。
  useEffect(() => {
    const controller = new AbortController();
    setLoadError(undefined);
    api<DriveOptions>(`${path}/options`, { signal: controller.signal }).then(value => {
      if (controller.signal.aborted) return;
      setOptions(value);
      setForm(existing => existing ?? initialForm(value));
      setResult(undefined);
    }, (error: ApiError) => { if (!controller.signal.aborted) setLoadError(error); });
    return () => controller.abort();
  }, [path, attempt]);

  const draft = useMemo(() => options && form ? driveChangeFrom(options, form) : undefined, [options, form]);
  const body = draft && "change" in draft ? JSON.stringify(draft.change) : undefined;

  useEffect(() => {
    setSaveError(undefined);
    if (!body) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      api<DriveChangePreview>(`${path}/preview`, { method: "POST", body, signal: controller.signal }).then(
        data => { if (!controller.signal.aborted) setResult({ body, data }); },
        (error: ApiError) => { if (!controller.signal.aborted) setResult({ body, error }); },
      );
    }, PREVIEW_DELAY_MS);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [path, body, options]);

  // 只有与当前表单对应的预览才显示、才能保存。
  const current = result?.body === body ? result : undefined;
  const ready = Boolean(current?.data && !current.data.errors?.length);

  async function save() {
    if (!ready || !body || saving) return;
    setSaving(true);
    setSaveError(undefined);
    try {
      setSaved(await api<DriveChangePreview>(path, { method: "PUT", body }));
      dialog.current?.focus();
    } catch (error) {
      setSaveError(error as ApiError);
    } finally {
      setSaving(false);
    }
  }

  // 保存后先留住拔插清单，用户看完关闭时再通知调用方刷新。
  function close() {
    if (saving) return;
    if (saved) onSaved();
    onClose();
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") {
      event.stopPropagation();
      close();
      return;
    }
    if (event.key !== "Tab" || !dialog.current) return;
    const items = [...dialog.current.querySelectorAll<HTMLElement>("button, input, select, textarea")].filter(item => !item.matches(":disabled"));
    const active = document.activeElement;
    if (event.shiftKey && (active === items[0] || active === dialog.current)) {
      event.preventDefault();
      items[items.length - 1]?.focus();
    } else if (!event.shiftKey && active === items[items.length - 1]) {
      event.preventDefault();
      items[0]?.focus();
    }
  }

  const reload = <button type="button" className="secondary" onClick={() => setAttempt(value => value + 1)}>重新读取</button>;
  const failure = saveError ?? current?.error;

  let content;
  if (saved) {
    content = (
      <>
        <p className="alert success" role="status">记录已更新。请按下面的清单实际拔插线；拔插前先确认相关输出已关闭。</p>
        <CableList preview={saved} />
        <TextList title="已写入的改动" items={saved.changes} />
        <TextList title="请核对" items={saved.warnings} tone="warn" />
      </>
    );
  } else if (loadError) {
    content = <div className="alert error" role="alert"><p>{loadError.message}</p>{loadError.code !== "drive_not_reassignable" && reload}</div>;
  } else if (!options || !form || !draft) {
    content = <p className="dr-hint">正在读取可选端口…</p>;
  } else {
    content = (
      <>
        <p className="dr-hint">当前：{options.current.short_text}。这里只更新映射、接线与线圈台账的记录，不改变仪器输出；保存后请按清单实际拔插线。</p>
        <DriveFields options={options} form={form} update={change => setForm(existing => existing && { ...existing, ...change })} />
        <div className="dr-preview" aria-live="polite">
          {failure && <div className="alert error" role="alert"><p>{failure.message}</p>{failure.code !== "hardware_busy" && reload}</div>}
          {"hint" in draft ? <p className="dr-hint">{draft.hint}</p>
            : current?.data ? <PreviewPanel preview={current.data} />
              : !failure && <p className="dr-hint">正在核对改动…</p>}
        </div>
      </>
    );
  }

  return createPortal(
    <div className="dr-backdrop">
      <div className="dr-dialog" role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} ref={dialog} onKeyDown={onKeyDown}>
        <header><h2 id={titleId}>换端口：{quantity.label}</h2></header>
        <div className="dr-body">{content}</div>
        <footer>
          {saved ? <button type="button" onClick={close}>完成</button> : <>
            <button type="button" className="secondary" disabled={saving} onClick={close}>{loadError ? "关闭" : "取消"}</button>
            {!loadError && <button type="button" disabled={!ready || saving} onClick={() => void save()}>{saving ? "正在保存…" : "保存记录"}</button>}
          </>}
        </footer>
      </div>
    </div>,
    document.body,
  );
}
