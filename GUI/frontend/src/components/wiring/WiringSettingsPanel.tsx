import { settingItems, settingOptions, type WiringCatalog } from "./wiringCatalog";
import type { WiringSetting } from "./wiringTypes";

function Choice({ label, value, options, disabled, onChange }: {
  label: string; value: string; options: string[]; disabled: boolean; onChange: (value: string) => void;
}) {
  if (!options.length) {
    return <label><span>{label}</span>
      <input value={value} disabled={disabled} onChange={event => onChange(event.target.value)} />
    </label>;
  }
  const choices = value && !options.includes(value) ? [value, ...options] : options;
  return <label><span>{label}</span>
    <select value={value} disabled={disabled} onChange={event => onChange(event.target.value)}>
      {choices.map(option => <option key={option} value={option}>{option}</option>)}
    </select>
  </label>;
}

/** 设置列表：device / item / value 候选项来自端口档案与 objects。 */
export function WiringSettingsPanel({ settings, catalog, disabled, onChange, onAdd, onRemove }: {
  settings: WiringSetting[];
  catalog: WiringCatalog;
  disabled: boolean;
  onChange: (index: number, setting: WiringSetting) => void;
  onAdd: () => void;
  onRemove: (index: number) => void;
}) {
  const devices = [...new Set([...catalog.order, ...settings.map(setting => setting.device)])];
  return <fieldset className="wiring-panel wiring-settings" disabled={disabled} aria-label="设置列表">
    <div className="wiring-section-head"><h3>设置 <small>{settings.length}</small></h3>
      <button type="button" className="secondary" onClick={onAdd}>添加设置</button></div>
    {settings.length === 0 && <p className="wiring-help">这份接线没有设置项。</p>}
    {settings.map((setting, index) => {
      const device = catalog.devices[setting.device];
      const items = settingItems(device);
      const options = settingOptions(device, setting.item);
      return <div className="wiring-setting-row" key={`${setting.device}-${setting.item}-${index}`}>
        <Choice label={`设置 ${index + 1} 的器件`} value={setting.device} options={devices} disabled={disabled}
          onChange={value => onChange(index, { device: value, item: "", value: "" })} />
        <Choice label={`设置 ${index + 1} 的项目`} value={setting.item} options={items} disabled={disabled}
          onChange={value => onChange(index, { device: setting.device, item: value, value: "" })} />
        <Choice label={`设置 ${index + 1} 的取值`} value={setting.value} options={options} disabled={disabled}
          onChange={value => onChange(index, { ...setting, value })} />
        <button type="button" className="secondary wiring-danger" aria-label={`删除设置 ${index + 1}`} onClick={() => onRemove(index)}>删除</button>
      </div>;
    })}
  </fieldset>;
}
