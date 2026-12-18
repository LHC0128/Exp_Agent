# TEC103 温控器控制模块

## 概述

`tec_controller` 是光测未来 TEC103 温度控制器的 Python 控制模块，通过串口（RS485/TTL）使用 ASCII 指令与设备通信。

## 依赖

- `pyserial`：串口通信

安装：`pip install pyserial`

## 快速开始

```python
from tec_controller import TECInstrument

# 连接温控器
tec = TECInstrument(port="COM13")
tec.connect()

# 设置目标温度 25°C
tec.set_target_temperature(25.0)

# 查询当前温度
temp = tec.get_temperature()
print(f"{temp:.3f} °C")

# 使能输出
tec.set_enable(True)

# 关闭输出
tec.set_enable(False)

# 断开连接
tec.disconnect()
```

也支持上下文管理器用法：

```python
with TECInstrument("COM13") as tec:
    tec.set_target_temperature(30.0)
    print(tec.get_temperature())
```

## API 参考

### 连接管理

| 方法 | 说明 |
|------|------|
| `connect()` | 打开串口连接 |
| `disconnect()` | 关闭串口连接 |
| `connected` (属性) | 返回是否已连接 |

### 目标温度

| 方法 | 说明 |
|------|------|
| `set_target_temperature(temp, channel=1)` | 设置目标温度 (°C) |
| `get_target_temperature(channel=1)` | 查询目标温度 (°C) |

温度内部缩放系数为 100000，例如 `2500000` 代表 25.00000 °C。

### 实际温度

| 方法 | 说明 |
|------|------|
| `get_temperature(channel=1)` | 查询当前实际温度 (°C) |
| `get_resistance(channel=1)` | 查询传感器电阻值 (kΩ) |

未接传感器时返回 `NaN`。

### 输出控制

| 方法 | 说明 |
|------|------|
| `set_enable(enable, channel=1)` | 设置输出使能 (True/False) |
| `get_enable(channel=1)` | 查询输出使能状态 |
| `set_output_mode(mode, channel=1)` | 设置输出模式 (0~3) |
| `set_max_duty(percent, channel=1)` | 设置最大输出占空比 (0~90%) |
| `set_slope(slope, channel=1)` | 设置温度变化斜率 (°C/s) |

### PID 参数

| 方法 | 说明 |
|------|------|
| `set_pid(kp, ki, kd, channel=1)` | 设置 PID 参数 |
| `set_kp(value, channel=1)` | 设置比例系数 |
| `set_ki(value, channel=1)` | 设置积分系数 |
| `set_kd(value, channel=1)` | 设置微分系数 |
| `get_kp(channel=1)` | 查询比例系数 |
| `get_ki(channel=1)` | 查询积分系数 |
| `get_kd(channel=1)` | 查询微分系数 |

### 批量查询

| 方法 | 说明 |
|------|------|
| `query_key_data(mode=1)` | 一次性查询关键数据 (原始字符串) |
| `get_all_temperatures()` | 解析返回各通道温度及温控器自身温度 |

### 设备信息

| 方法 | 说明 |
|------|------|
| `get_model()` | 查询温控器型号代码 |
| `get_firmware_version()` | 固件版本号 (如 "1.0.0") |
| `get_error_code()` | 查询错误代码 |

## 串口参数

| 参数 | 值 |
|------|-----|
| 波特率 | 38400 (默认) |
| 数据位 | 8 |
| 停止位 | 1 |
| 校验位 | 无 |

## 实验中的可选连接

**当前状态（2026-12-18 起）：温控为外部。** TEC103 正在升级，已接到另一台电脑，用户在那台电脑监控温度，本机不能下发目标也不能读温度。
`params/devices.yaml`、`params/mapping.yaml` 与 LHC 装置映射（`params/setups/setup-8eb9fa0c/mapping.yaml`）已删除 TEC 条目；`temperature` 映射键与 `tec_controller` 仪器类别保留，新 TEC 接回后恢复映射条目即重新程控（驱动可能重写）。
没有 `temperature` 映射时：

- 实验不连接 TEC，温度块记 `mode: external`（`controlled_by_experiment: false`）；
- `SET_TEC_TARGET` 为真的实验在预检拒绝「温控为外部（TEC 升级中），未接入程控」，参数保留；
- 固定目标温度（`temperature`、`TEC_TEMPERATURE` 等）只做安全限值校验并原样记录为外部维持的目标；
- 逐点回读温度的实验（`pi-width-scan`、`bperp-null`）温度列留空。
- `Temp_Switch` 仍接加热回路（用户 2026-12-18 确认），采集时序的温控关闭窗口照常起作用。

普通气室实验连接成功时，只调用 `set_target_temperature()` 下发 UI 目标温度，不调用 TEC 启停或温度判稳；快照中的未知实测温度为 `null`。`Temp_Switch` 采集门控仍独立执行，详见[统一采集规范](../acquisition_timing.md)。

正式实验会尝试连接 `params/mapping.yaml` 中配置的 TEC 串口（当前为 `COM13`）。若该串口
已被 TEC 桌面温控软件占用，实验会输出警告并继续运行：

- 不再设置 TEC 目标温度，也不等待温度稳定；
- 仍按原流程控制 DG900 的 `Temp_Switch`，在采集窗口关闭温控磁场并在之后恢复；
- 不会用目标温度冒充实测值；记录温控状态的新模式工作流会把
  `initial_temperature_c` 写为 `null`，并记录
  `temperature_control.control_source: external_software`；
- 操作者必须在外部温控软件中确认目标温度和温控状态。

`temperature-switch-pid-cycle`（温控开关 PID 周期测试）已代码归档，GUI 仅保留卡片，不提供运行、参数或历史入口，旧 API 返回 410。采集脚本与离线分析脚本位于 [`old/experiments/experiments/`](../../old/experiments/README.md)，参数和历史数据原位保留。

其历史方案要求独占连接 TEC 串口，没有 TEC 连接时不会降级运行；专用 TEC 启停、初始判稳、可选 PID 写入、周期时序与安全收尾保持原样，不套用普通气室采集协议。归档脚本仍包含仪器操作，不可作为无硬件检查执行。

## 命令格式

所有 ASCII 指令以 `@` 结尾，响应以 `@\r\n` 结尾：

- 查询：`TC1:TG=?@` → `OKTC1:TG=2500000@\r\n`
- 设置：`TC1:TG=2500000@` → `OKTC1:TG=2500000@\r\n`
- 通道一前缀 `TC1`，通道二前缀 `TC2`
