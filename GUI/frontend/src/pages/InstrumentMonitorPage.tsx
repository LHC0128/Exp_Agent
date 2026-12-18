import { useEffect, useRef, useState } from "react";

import { api } from "../api";
import { PageHead } from "../components/PageHead";
import type { components } from "../types/openapi";

import "./instrumentMonitor.css";

export type MonitorResponse = components["schemas"]["InstrumentMonitorResponse"];
type MonitorDevice = components["schemas"]["MonitorDevice"];
type MonitorEntry = components["schemas"]["MonitorEntry"];
type MonitorChange = components["schemas"]["MonitorChange"];

const POLL_MS = 1500;
const HISTORY_POINTS = 120;
/** 开关类设置项：值为真表示输出打开。锁相节点按路径末段判断（如 sigouts/0/on）。 */
const SWITCH = /(^|[/_])(output|enable|enabled|emission|on|state)$/;
/** 锁相信号输出开关以 0/1 整数写入，按开关判断；解调器 enable 是数据传输开关，不算输出。 */
const LOCKIN_OUTPUT_SWITCH = /^sigouts\/\d+\/on$/;

type RowState = "on" | "off" | "shut" | "none";
export type MonitorRow = {
  key: string;
  label: string;
  where: string;
  detail: string;
  state: RowState;
  updated: number;
};

export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "开" : "关";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return String(value);
    if (Number.isInteger(value)) return String(value);
    return Number(value.toPrecision(6)).toString();
  }
  if (typeof value === "object") {
    return Object.entries(value as Record<string, unknown>).map(([k, v]) => `${k}=${formatValue(v)}`).join(" · ");
  }
  return String(value);
}

function shortQuantity(quantity: string): string {
  // 锁相节点去掉 /devXXXX/ 前缀，其余保持方法名去前缀后的写法。
  return quantity.replace(/^\/[^/]+\//, "");
}

function rowKey(entry: MonitorEntry): string {
  if (entry.channel !== null) return `CH${entry.channel}`;
  const node = shortQuantity(entry.quantity).match(/^(\w+)\/(\d+)\//);
  return node ? `${node[1]} ${node[2]}` : "设备";
}

function entryValue(entry: MonitorEntry): unknown {
  return entry.set ? entry.set.value : entry.read?.value;
}

/** 开关类设置项的开关状态；不是开关时返回 undefined。 */
export function switchState(quantity: string, value: unknown): boolean | undefined {
  const name = shortQuantity(quantity);
  if (!SWITCH.test(name)) return undefined;
  if (typeof value === "boolean") return value;
  if (LOCKIN_OUTPUT_SWITCH.test(name) && (value === 0 || value === 1)) return value === 1;
  return undefined;
}

function entryTime(entry: MonitorEntry): number {
  return Math.max(entry.set?.timestamp ?? 0, entry.read?.timestamp ?? 0);
}

export function deviceRows(device: MonitorDevice): MonitorRow[] {
  const groups = new Map<string, MonitorEntry[]>();
  for (const entry of device.entries) {
    const key = rowKey(entry);
    groups.set(key, [...(groups.get(key) ?? []), entry]);
  }
  return Array.from(groups, ([key, entries]) => {
    const labels = Array.from(new Set(entries.flatMap(entry => entry.mappings.map(m => m.label))));
    const switches = entries.filter(entry => switchState(entry.quantity, entryValue(entry)) !== undefined);
    let state: RowState = "none";
    if (switches.some(entry => switchState(entry.quantity, entryValue(entry)))) state = "on";
    else if (switches.length) state = switches.some(entry => entry.set?.phase === "shutdown") ? "shut" : "off";
    const detail = entries
      .filter(entry => !switches.includes(entry))
      .map(entry => {
        const read = entry.set && entry.read && formatValue(entry.read.value) !== formatValue(entry.set.value)
          ? `（读 ${formatValue(entry.read.value)}）` : "";
        return `${shortQuantity(entry.quantity)} ${formatValue(entryValue(entry))}${read}`;
      })
      .join(" · ");
    return {
      key, label: labels.join(" / ") || key, where: key, detail: detail || "—", state,
      updated: Math.max(...entries.map(entryTime)),
    };
  });
}

const STATE_TEXT: Record<RowState, string> = { on: "输出中", off: "关闭", shut: "收尾已关", none: "已设置" };

function ago(timestamp: number | null | undefined, now: number): string {
  if (!timestamp) return "—";
  const seconds = Math.max(0, Math.round(now - timestamp));
  if (seconds < 60) return `${seconds} s 前`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分前`;
  return new Date(timestamp * 1000).toLocaleTimeString("zh-CN", { hour12: false });
}

function clock(timestamp: number): string {
  return new Date(timestamp * 1000).toLocaleTimeString("zh-CN", { hour12: false });
}

function experimentName(kind: string): string {
  return kind.replace(/^experiment:/, "").replace(/^script:/, "脚本 ");
}

function Banner({ data, now }: { data: MonitorResponse; now: number }) {
  const job = data.job;
  if (!job) {
    return <div className="im-banner idle" role="status"><i /><strong>暂无记录</strong>
      <span>还没有实验上报仪器状态。经 GUI 运行实验后，这里显示实验程序自己设置和回读的值。</span></div>;
  }
  const active = job.status === "queued" || job.status === "running";
  const name = experimentName(job.kind);
  let tone = "ok", title: string, detail: string;
  if (active && data.phase === "shutdown") {
    tone = "work"; title = `安全收尾中 · ${name}`; detail = `收尾动作逐项上报 · ${ago(data.updated_at, now)}`;
  } else if (active) {
    tone = "work"; title = `运行中 · ${name}`; detail = `阶段 ${job.stage} · 实验上报 ${ago(data.updated_at, now)}`;
  } else {
    const verdict = job.status === "completed" ? "已完成" : job.status === "cancelled" ? "已取消" : "失败";
    tone = job.status === "completed" ? "ok" : "bad";
    title = `${verdict} · ${name}`;
    detail = data.final ? "子进程退出前已补发最终状态" : "未收到最终状态（子进程可能异常退出），以下为最后一次上报";
  }
  return <div className={`im-banner ${tone}`} role="status"><i /><strong>{title}</strong><span>{detail}</span></div>;
}

function Sparkline({ points }: { points: number[] }) {
  if (points.length < 2) return <svg className="im-spark" viewBox="0 0 300 48" aria-hidden="true" />;
  const min = Math.min(...points), max = Math.max(...points);
  const span = max - min || 1;
  const path = points.map((value, index) => {
    const x = (index / (points.length - 1)) * 300;
    const y = 42 - ((value - min) / span) * 36;
    return `${index ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`;
  }).join(" ");
  return (
    <svg className="im-spark" viewBox="0 0 300 48" preserveAspectRatio="none" aria-hidden="true">
      <path className="grid" d="M0 12H300M0 24H300M0 36H300" />
      <path className="line" d={path} />
    </svg>
  );
}

function changeText(change: MonitorChange): string {
  const target = change.mappings.map(m => m.label).join(" / ") || `${change.device_label}${change.channel !== null ? ` CH${change.channel}` : ""}`;
  return `${target} · ${shortQuantity(change.quantity)} → ${formatValue(switchState(change.quantity, change.value) ?? change.value)}`;
}

function changeTone(change: MonitorChange): string {
  if (change.phase === "shutdown") return "muted";
  if (switchState(change.quantity, change.value)) return "warn";
  return "accent";
}

export function InstrumentMonitorPage() {
  const [data, setData] = useState<MonitorResponse>();
  const [error, setError] = useState<string>();
  const [now, setNow] = useState(() => Date.now() / 1000);
  const history = useRef(new Map<string, { job: string; points: number[]; last: number }>());

  useEffect(() => {
    const controller = new AbortController();
    let pending = false;
    const refresh = async () => {
      if (pending) return;
      pending = true;
      try {
        const body = await api<MonitorResponse>("/api/instrument-monitor", { signal: controller.signal });
        if (controller.signal.aborted) return;
        const jobId = body.job?.id ?? "";
        for (const value of body.values) {
          if (typeof value.value !== "number") continue;
          const record = history.current.get(value.key);
          if (!record || record.job !== jobId) {
            history.current.set(value.key, { job: jobId, points: [value.value], last: value.timestamp });
          } else if (value.timestamp !== record.last) {
            record.points = [...record.points, value.value].slice(-HISTORY_POINTS);
            record.last = value.timestamp;
          }
        }
        setData(body);
        setError(undefined);
      } catch (reason) {
        if (!controller.signal.aborted) setError(String(reason));
      } finally {
        pending = false;
        setNow(Date.now() / 1000);
      }
    };
    refresh();
    const timer = window.setInterval(refresh, POLL_MS);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);

  const devices = (data?.devices ?? []).map(device => ({ device, rows: deviceRows(device) }));
  const rows = devices.flatMap(item => item.rows.map(row => ({ ...row, device: item.device })));
  const open = rows.filter(row => row.state === "on");
  const counts = {
    on: open.length,
    off: rows.filter(row => row.state === "off" || row.state === "shut").length,
    set: rows.filter(row => row.state === "none").length,
  };
  const active = data?.job && (data.job.status === "queued" || data.job.status === "running");
  const changes = [...(data?.changes ?? [])].reverse().slice(0, 60);

  return (
    <section className="instrument-monitor">
      <PageHead eyebrow="Instrument Monitor" title="仪器监控"
        description="实验运行时由实验程序上报自己设置和回读的值，不另行连接仪器。显示的是软件记录值，仪器面板上的手动改动和故障不会出现在这里。" />
      {error && <div className="alert error" role="alert">读取监控数据失败：{error}</div>}
      {data?.mapping_error && <div className="alert" role="alert">设备库或映射读取失败，以下按原始地址显示：{data.mapping_error}</div>}
      {!data && !error && <p className="alert" role="status">正在读取…</p>}
      {data && <>
        <div className="im-summary">
          <Banner data={data} now={now} />
          {rows.length > 0 && <div className="im-counts" aria-label="通道统计">
            <span className="on">输出中 {counts.on}</span>
            <span className="off">关闭 {counts.off}</span>
            <span className="set">其他已设置 {counts.set}</span>
          </div>}
        </div>

        {open.length > 0 && <section className="im-card im-open">
          <div className="im-card-head"><h2>{active ? "当前打开的输出" : "最后记录为打开的输出"}</h2>
            <span>{active ? "实验结束时由安全收尾统一处理" : "实验明确要求保持的输出，或收尾未上报关闭"}</span></div>
          <div className="im-chips">
            {open.map(row => <span key={`${row.device.key}:${row.key}`}><b>{row.label}</b>{row.device.label}{row.where !== "设备" ? ` · ${row.where}` : ""}</span>)}
          </div>
        </section>}

        <div className="im-layout">
          <div className="im-devices">
            {devices.length === 0 && data.job && <p className="im-empty">本次任务尚未上报仪器调用。</p>}
            {devices.map(({ device, rows: deviceRowList }) => (
              <section className="im-card" key={device.key} aria-label={device.label}>
                <div className="im-card-head">
                  <h3>{device.label}{device.model ? <small>{device.model}</small> : null}</h3>
                  <span title={device.resource}>{device.known ? device.mappings.map(m => m.label).join(" · ") : `未登记设备 · ${device.resource || device.device_id}`}</span>
                </div>
                <div className="im-table" role="table">
                  <div className="im-row head" role="row"><span>物理量</span><span>通道</span><span>当前设置</span><span>状态</span><span>更新</span></div>
                  {deviceRowList.map(row => (
                    <div className="im-row" role="row" key={row.key}>
                      <span className="label">{row.label}</span>
                      <span className="mono muted">{row.where}</span>
                      <span className="mono detail">{row.detail}</span>
                      <span><span className={`im-pill ${row.state}`}>{STATE_TEXT[row.state]}</span></span>
                      <span className="muted">{ago(row.updated, now)}</span>
                    </div>
                  ))}
                </div>
              </section>
            ))}
          </div>

          <aside className="im-side">
            <section className="im-card pad">
              <div className="im-card-head bare"><h3>实验上报值</h3><span>本页打开期间的走势</span></div>
              {data.values.length === 0 && <p className="im-empty">实验未上报数值。实验可调用 report_value 上报当前扫描点或实时读数。</p>}
              {data.values.map(value => {
                const points = history.current.get(value.key)?.points ?? [];
                return (
                  <div className="im-value" key={value.key}>
                    <div><span>{value.label ?? value.key}</span>
                      <strong className="mono">{formatValue(value.value)}{value.unit && <small>{value.unit}</small>}</strong></div>
                    {typeof value.value === "number" && <Sparkline points={points} />}
                    <div className="mono muted small"><span>{points.length} 点</span><span>{ago(value.timestamp, now)}</span></div>
                  </div>
                );
              })}
            </section>
            <section className="im-card pad">
              <div className="im-card-head bare"><h3>设置变更记录</h3>
                <span>{data.changes_dropped ? `最近 ${data.changes.length} 条，另有 ${data.changes_dropped} 条未上报` : "本次运行"}</span></div>
              {changes.length === 0 && <p className="im-empty">暂无设置变更。</p>}
              <ol className="im-log">
                {changes.map((change, index) => (
                  <li key={`${change.timestamp}:${index}`}>
                    <span className="mono muted">{clock(change.timestamp)}</span>
                    <i className={changeTone(change)} />
                    <span>{changeText(change)}</span>
                  </li>
                ))}
              </ol>
              {data.journal_dropped > 0 && <p className="im-empty">另有 {data.journal_dropped} 条驱动记录在子进程内丢弃。</p>}
            </section>
          </aside>
        </div>
      </>}
    </section>
  );
}
