import { useMemo, useState, type Dispatch, type SetStateAction } from "react";
import type { ParameterGroup, ParameterLayout, ParameterValue, ParameterValues, SchemaField } from "../types/api";
import { Field, SelectField } from "./FormFields";
import { useUnsavedChanges } from "./NavigationGuard";
import { defaultParameterLayout, parseArrayValue } from "./workflow/parameterLayout";

/**
 * 通用实验参数分组编辑器：基础/高级两组，支持拖动排序、上下移动与跨组移动。
 *
 * 值更新由调用方的 `updateValue` 处理（可带回派生字段刷新），布局与折叠状态由调用方持有。
 */
export function ExperimentParameterGroups({ fields, values, layout, setLayout, advancedCollapsed,
  setAdvancedCollapsed, updateValue }: {
  fields: SchemaField[];
  values: ParameterValues;
  layout: ParameterLayout;
  setLayout: Dispatch<SetStateAction<ParameterLayout>>;
  advancedCollapsed: boolean;
  setAdvancedCollapsed: Dispatch<SetStateAction<boolean>>;
  updateValue: (field: SchemaField, value: ParameterValue) => void;
}) {
  const [dragging, setDragging] = useState<string>();
  const [dropTarget, setDropTarget] = useState<string>();
  const [arrayDrafts, setArrayDrafts] = useState<Record<string, string>>({});
  // 数组草稿与已提交值不一致时拦截离页，与页面统一表单行为一致。
  useUnsavedChanges(Object.entries(arrayDrafts).some(([name, draft]) => draft !== (Array.isArray(values[name]) ? values[name].join(", ") : "")));
  const fieldsByName = useMemo(() => new Map(fields.map((field) => [field.name, field])), [fields]);
  const moveParameter = (name: string, group: ParameterGroup, before?: string) => setLayout((current) => {
    const next: ParameterLayout = {
      basic: current.basic.filter((item) => item !== name),
      advanced: current.advanced.filter((item) => item !== name),
    };
    const index = before ? next[group].indexOf(before) : -1;
    next[group].splice(index >= 0 ? index : next[group].length, 0, name);
    return next;
  });
  const reorderParameter = (name: string, direction: -1 | 1) => setLayout((current) => {
    const group: ParameterGroup = current.basic.includes(name) ? "basic" : "advanced";
    const index = current[group].indexOf(name);
    const target = index + direction;
    if (index < 0 || target < 0 || target >= current[group].length) return current;
    const next = { basic: [...current.basic], advanced: [...current.advanced] };
    [next[group][index], next[group][target]] = [next[group][target], next[group][index]];
    return next;
  });
  const resetLayout = () => setLayout(defaultParameterLayout(fields));
  const finishDrop = (group: ParameterGroup, before?: string) => {
    if (dragging && dragging !== before) moveParameter(dragging, group, before);
    setDragging(undefined); setDropTarget(undefined);
  };
  const renderInput = (field: SchemaField) => {
    const value = values[field.name] ?? field.default;
    const label = `${field.label}${field.unit ? ` (${field.unit})` : ""}`;
    const disabled = Boolean(field.read_only);
    if (field.options) {
      return (
        <SelectField label={label} value={typeof value === "string" || typeof value === "number" ? value : ""} disabled={disabled} onChange={(selected) => {
          const matched = field.options?.find((option) => String(option.value) === selected);
          updateValue(field, matched?.value ?? selected);
        }}>
          {field.options.length
            ? field.options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)
            : <option value="">未找到可选文件</option>}
        </SelectField>
      );
    }
    if (field.type === "boolean") {
      return (
        <SelectField label={label} value={String(Boolean(value))} disabled={disabled} onChange={(selected) => updateValue(field, selected === "true")}>
          <option value="true">是</option><option value="false">否</option>
        </SelectField>
      );
    }
    if (field.type === "string") {
      return (
        <Field
          label={label}
          value={typeof value === "string" ? value : ""}
          type="text"
          disabled={disabled}
          onChange={(next) => updateValue(field, next)}
        />
      );
    }
    if (field.type === "array") {
      const draft = arrayDrafts[field.name] ?? (Array.isArray(value) ? value.join(", ") : "");
      return (
        <Field
          label={label}
          value={draft}
          type="text"
          disabled={disabled}
          onChange={(next) => setArrayDrafts((old) => ({ ...old, [field.name]: next }))}
          onBlur={() => {
            const parsed = parseArrayValue(draft, field.default);
            const committed = Array.isArray(value) ? value.join(", ") : "";
            setArrayDrafts((old) => ({ ...old, [field.name]: parsed ? parsed.value.join(", ") : committed }));
            if (parsed) updateValue(field, parsed.value);
          }}
        />
      );
    }
    return (
      <Field
        label={label}
        value={typeof value === "number" ? value : Number(value)}
        disabled={disabled}
        min={field.minimum}
        max={field.maximum}
        onChange={(next) => updateValue(field, field.type === "integer" ? Math.trunc(next) : next)}
      />
    );
  };

  const renderGroup = (group: ParameterGroup, title: string) => {
    const collapsed = group === "advanced" && advancedCollapsed;
    return (
      <section
        className={`parameter-group ${collapsed ? "collapsed" : ""} ${dragging ? "drag-active" : ""}`}
        onDragOver={(event) => { event.preventDefault(); setDropTarget(`${group}:end`); }}
        onDrop={(event) => { event.preventDefault(); finishDrop(group); }}
      >
        <div className="parameter-group-head">
          <div><h3>{title}</h3><span>{layout[group].length}</span></div>
          <div className="parameter-group-actions">
            {group === "basic" && <button className="icon-button" title="恢复默认分类和顺序" aria-label="恢复默认分类和顺序" onClick={resetLayout}>↺</button>}
            {group === "advanced" && <button className="icon-button collapse-button" title={collapsed ? "展开高级参数" : "收起高级参数"} aria-label={collapsed ? "展开高级参数" : "收起高级参数"} aria-expanded={!collapsed} onClick={() => setAdvancedCollapsed((current) => !current)}>{collapsed ? "▸" : "▾"}</button>}
          </div>
        </div>
        {!collapsed && (
          <div className="parameter-list">
            {layout[group].map((name, index) => {
              const field = fieldsByName.get(name);
              if (!field) return null;
              const targetKey = `${group}:${name}`;
              return (
                <div
                  className={`parameter-item ${dragging === name ? "is-dragging" : ""} ${dropTarget === targetKey ? "drop-before" : ""}`}
                  key={name}
                  onDragOver={(event) => { event.preventDefault(); event.stopPropagation(); setDropTarget(targetKey); }}
                  onDrop={(event) => { event.preventDefault(); event.stopPropagation(); finishDrop(group, name); }}
                >
                  <div className="parameter-tools">
                    <span className="drag-handle" draggable title="拖动参数" aria-label={`拖动${field.label}`} onDragStart={(event) => { setDragging(name); event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", name); }} onDragEnd={() => { setDragging(undefined); setDropTarget(undefined); }}>⋮⋮</span>
                    <button className="icon-button" title="上移" aria-label={`${field.label}上移`} disabled={index === 0} onClick={() => reorderParameter(name, -1)}>↑</button>
                    <button className="icon-button" title="下移" aria-label={`${field.label}下移`} disabled={index === layout[group].length - 1} onClick={() => reorderParameter(name, 1)}>↓</button>
                    <button className="icon-button" title={group === "basic" ? "移至高级参数" : "移至基础参数"} aria-label={group === "basic" ? `${field.label}移至高级参数` : `${field.label}移至基础参数`} onClick={() => moveParameter(name, group === "basic" ? "advanced" : "basic")}>⇄</button>
                  </div>
                  {renderInput(field)}
                </div>
              );
            })}
            {layout[group].length === 0 && <div className="parameter-empty">暂无参数</div>}
            <div className={`parameter-drop-end ${dropTarget === `${group}:end` ? "active" : ""}`} />
          </div>
        )}
      </section>
    );
  };

  return <div className={`parameter-layout ${advancedCollapsed ? "advanced-collapsed" : ""}`}>
    {renderGroup("basic", "基础参数")}{renderGroup("advanced", "高级参数")}
  </div>;
}
